"""Runs many games in parallel worker processes.

The parent process owns the database (single writer); workers only play and
hand their records back. A batch is resumable: a job whose `job_id` is
already stored under the run is skipped, so an interrupted batch continues
where it stopped. "Already stored" means played from the very same job: the
stored game carries the hash of its job (`game.job_hash`), and a job with a
known id but another hash stops the batch with an error instead of being
skipped. In the same way a run is tied to the configuration it was created
with (`Store.ensure_run`). Since every game is a pure function of its job (seed
included), the stored games are the same for any number of workers and any
completion order.
"""

import collections
import concurrent.futures
import multiprocessing
import os
import signal
import sys
import threading
import time
import traceback

from .build import engine_build_info, file_sha256
from .config import ConfigError
from .game import GameAborted, job_hash, play_game
from .seeds import derive_seed
from .store import Store
from .uci import watch_parent


def job_seed(run_seed, purpose, index):
    """The game seed of job `index` of `purpose` under `run_seed`."""
    return derive_seed(run_seed, purpose, index)


class Cancelled(Exception):
    """The pool's cancel signal stopped a game between two moves."""


# Set in pool workers by `_worker_init`: the pool's cancel signal.
_CANCEL = None


def lower_priority():
    """Lowers the priority of this process (and of the engines it starts,
    which inherit it). Games are decided by node counts only, so this never
    changes a record; the screens and the server get the CPU first."""
    if sys.platform == "win32":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            below_normal = 0x00004000
            kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), below_normal)
        except (AttributeError, OSError):
            pass
    elif hasattr(os, "nice"):
        try:
            os.nice(5)
        except OSError:
            pass


def _worker_init(cancel_event, low_priority):
    """Initializer of pool workers.

    - `watch_parent`: a worker whose parent died stops its engines and ends.
    - Ctrl+C is ignored: on Windows a console Ctrl+C reaches every process of
      the console, on Linux the whole foreground process group (the engines
      inherit the ignored signal). The parent decides, and stops the games
      through the cancel signal instead.
    - The cancel signal is checked after every move (`_check_cancel`).
    """
    watch_parent()
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (ValueError, OSError):
        pass
    global _CANCEL
    _CANCEL = cancel_event
    if low_priority:
        lower_priority()


def _check_cancel(record):
    if _CANCEL is not None and _CANCEL.is_set():
        raise Cancelled("the pool was asked to stop")


def _play_job(job, config, build, allow_build_change=False):
    """Worker entry point: never raises, always returns a small dict.

    The engine binary is hashed before and after the game: a game played
    while the binary was being replaced is not stored under the wrong build
    hash but reported as a failure (and played again on the next run).
    In a pool worker the cancel signal is checked after every move; a
    cancelled game closes its engines and reports kind "cancelled".
    """
    job_id = str(job.get("job_id", "game")) if isinstance(job, dict) else "game"
    try:
        before = file_sha256(config.engine_path)
        if before != build["binary_sha256"]:
            if not allow_build_change:
                return {
                    "ok": False,
                    "job_id": job_id,
                    "kind": "build_changed",
                    "detail": f"engine binary is now {before[:12]}..., the batch started with "
                    f"{build['binary_sha256'][:12]}...",
                }
            build = engine_build_info(config.engine_path, config.root)
        result = play_game(job, config, build, on_move=_check_cancel if _CANCEL is not None else None)
        if file_sha256(config.engine_path) != build["binary_sha256"]:
            return {
                "ok": False,
                "job_id": job_id,
                "kind": "build_changed",
                "detail": "the engine binary was replaced while the game was being played",
            }
        return {"ok": True, "job_id": job_id, "result": result}
    except ConfigError as exc:
        return {"ok": False, "job_id": job_id, "kind": "config", "detail": str(exc)}
    except GameAborted as exc:
        return {"ok": False, "job_id": job_id, "kind": "aborted", "detail": str(exc)}
    except Cancelled as exc:
        return {"ok": False, "job_id": job_id, "kind": "cancelled", "detail": str(exc)}
    except Exception:  # noqa: BLE001 - a worker must report, not die
        return {"ok": False, "job_id": job_id, "kind": "exception", "detail": traceback.format_exc()}


class PoolBroken(ConfigError):
    """The worker pool broke too often in a short time."""


class JobPool:
    """A spawn process pool that plays jobs (`_play_job`).

    - `submit(job)` queues a job; `poll(timeout)` returns the finished ones
      as (job, outcome) pairs, outcome being the worker dict.
    - When a worker process dies the executor breaks (`BrokenProcessPool`):
      the pool is made again and the jobs that were in it are submitted again
      (same seed, same game). Three breaks within ten minutes raise
      `PoolBroken`.
    - `cancel()` sets the cancel signal: running games stop after their
      current move and report kind "cancelled".
    - `on_done` (optional) is called from a pool thread whenever a job
      finishes (a wake-up hook; it must not block).
    """

    BREAK_LIMIT = 3
    BREAK_WINDOW_S = 600.0

    def __init__(self, workers, config, build, allow_build_change=False, low_priority=True, on_done=None):
        self.workers = max(1, int(workers))
        self.config = config
        self.build = build
        self.allow_build_change = allow_build_change
        self.low_priority = low_priority
        self.on_done = on_done
        self.context = multiprocessing.get_context("spawn")
        self.cancel_event = self.context.Event()
        self.executor = None
        self.active = {}
        self.breaks = collections.deque()
        self.rebuilds = 0  # every break, for the reports (never trimmed)
        self.closed = False
        self._lock = threading.Lock()

    def _make(self):
        self.executor = concurrent.futures.ProcessPoolExecutor(
            max_workers=self.workers,
            mp_context=self.context,
            initializer=_worker_init,
            initargs=(self.cancel_event, self.low_priority),
        )

    def _notify(self, _future):
        if self.on_done is not None:
            try:
                self.on_done()
            except Exception:  # noqa: BLE001 - a wake-up hook must not break the pool
                pass

    def submit(self, job):
        if self.closed:
            raise RuntimeError("the pool is closed")
        if self.executor is None:
            self._make()
        future = self.executor.submit(_play_job, job, self.config, self.build, self.allow_build_change)
        with self._lock:
            self.active[future] = job
        future.add_done_callback(self._notify)
        return future

    @property
    def in_flight(self):
        with self._lock:
            return len(self.active)

    def running_jobs(self):
        with self._lock:
            return list(self.active.values())

    def poll(self, timeout=0.0):
        """Finished jobs as (job, outcome) pairs; waits up to `timeout`
        seconds for the first one (None: until one finishes)."""
        with self._lock:
            futures = list(self.active)
        if not futures:
            return []
        done, _ = concurrent.futures.wait(
            futures, timeout=timeout, return_when=concurrent.futures.FIRST_COMPLETED
        )
        out = []
        broken = False
        for future in done:
            with self._lock:
                job = self.active.pop(future, None)
            if job is None:
                continue
            try:
                outcome = future.result()
            except concurrent.futures.process.BrokenProcessPool:
                broken = True
                with self._lock:
                    self.active[future] = job
                continue
            except concurrent.futures.CancelledError:
                continue
            out.append((job, outcome))
        if broken:
            self._rebuild()
        return out

    def _rebuild(self):
        now = time.monotonic()
        self.breaks.append(now)
        self.rebuilds += 1
        while self.breaks and now - self.breaks[0] > self.BREAK_WINDOW_S:
            self.breaks.popleft()
        with self._lock:
            jobs = list(self.active.values())
            self.active.clear()
        old = self.executor
        self.executor = None
        if old is not None:
            old.shutdown(wait=False, cancel_futures=True)
        if len(self.breaks) >= self.BREAK_LIMIT:
            self.closed = True
            raise PoolBroken(
                f"the worker processes died {len(self.breaks)} times within "
                f"{int(self.BREAK_WINDOW_S // 60)} minutes; computing stopped"
            )
        for job in jobs:
            self.submit(job)

    def reopen(self):
        """After `PoolBroken`: computing may start again (the "다시 시도"
        button); the break count starts from zero."""
        if self.cancel_event.is_set():
            return False
        self.breaks.clear()
        self.closed = False
        return True

    def cancel(self):
        self.cancel_event.set()

    def close(self, cancel=False, wait=True):
        """Stops the pool. With `cancel` the running games stop after their
        current move; with `wait=False` nothing is waited for."""
        self.closed = True
        if cancel:
            self.cancel_event.set()
        with self._lock:
            futures = list(self.active)
            self.active.clear()
        for future in futures:
            future.cancel()
        if self.executor is not None:
            self.executor.shutdown(wait=wait, cancel_futures=True)
            self.executor = None


def check_jobs(jobs):
    seen = set()
    for job in jobs:
        job_id = job.get("job_id")
        if not isinstance(job_id, str) or not job_id:
            raise ConfigError("every job needs a non-empty string job_id")
        if job_id in seen:
            raise ConfigError(f"duplicate job_id {job_id!r}")
        seen.add(job_id)


def run_batch(
    jobs,
    config,
    db_path,
    run_name,
    workers=None,
    purpose=None,
    run_seed=None,
    progress=None,
    allow_build_change=False,
    stop_after_failures=20,
):
    """Plays every unfinished job of `jobs` and stores the games.

    `progress(done, total, outcome)` is called in the parent after each job;
    `outcome` is the worker dict ({"ok": True, "result": ...} or a failure).
    Returns a summary dict.
    """
    jobs = list(jobs)
    check_jobs(jobs)
    if run_seed is not None:
        # A job without a seed gets one from (run seed, purpose, job id).
        jobs = [
            job if "seed" in job else dict(job, seed=job_seed(run_seed, purpose or run_name, job["job_id"]))
            for job in jobs
        ]
    workers = int(workers) if workers else config.concurrency
    workers = max(1, workers)
    build = engine_build_info(config.engine_path, config.root)
    started = time.monotonic()
    summary = {
        "run": run_name,
        "total": len(jobs),
        "skipped": 0,
        "played": 0,
        "failed": 0,
        "failures": [],
        "workers": workers,
        "build": build,
        "wall_s": 0.0,
        "stopped_early": False,
    }

    with Store(db_path) as store:
        run_id = store.ensure_run(
            run_name, config, build, purpose=purpose, run_seed=run_seed
        )
        summary["run_id"] = run_id
        done = store.finished_job_hashes(run_id)
        done_ids = set(done)
        # A stored game only counts as "this job, finished" when it was
        # played from exactly this job: same players, budgets, seed,
        # opening, referee and configuration. A job that merely shares the
        # id (the tool was run again with another B, another talent
        # multiplier, another profile, ...) must not be skipped.
        changed = []
        for job in jobs:
            stored = done.get(job["job_id"])
            if stored is not None and stored != job_hash(job, config):
                changed.append(job["job_id"])
        if changed:
            raise ConfigError(
                f"run {run_name!r} already holds {len(changed)} of these jobs played under other "
                f"settings (first: {changed[0]!r}). Stored games are never reused for a different "
                "job: use another run name or another database"
            )
        if done_ids and not allow_build_change:
            others = store.run_binaries(run_id) - {build["binary_sha256"]}
            if others:
                raise ConfigError(
                    f"run {run_name!r} was started with another engine binary "
                    f"({sorted(others)[0][:12]}..., now {build['binary_sha256'][:12]}...); "
                    "use a new run name or allow the build change"
                )
        pending = collections.deque(job for job in jobs if job["job_id"] not in done_ids)
        summary["skipped"] = len(jobs) - len(pending)
        total = len(jobs)
        done = summary["skipped"]

        def handle(outcome):
            nonlocal done
            done += 1
            if outcome["ok"]:
                store.save_game(run_id, outcome["result"])
                summary["played"] += 1
            else:
                store.save_failure(run_id, outcome["job_id"], outcome["kind"], outcome["detail"])
                summary["failed"] += 1
                summary["failures"].append(
                    {"job_id": outcome["job_id"], "kind": outcome["kind"], "detail": outcome["detail"]}
                )
            if progress is not None:
                progress(done, total, outcome)

        def too_many_failures():
            if any(f["kind"] == "build_changed" for f in summary["failures"]):
                return True
            return stop_after_failures and summary["failed"] >= stop_after_failures

        if workers == 1:
            while pending and not too_many_failures():
                handle(_play_job(pending.popleft(), config, build, allow_build_change))
        elif pending:
            pool = JobPool(workers, config, build, allow_build_change)
            finished_cleanly = False
            try:
                while (pending or pool.in_flight) and not too_many_failures():
                    while pending and pool.in_flight < workers * 2:
                        pool.submit(pending.popleft())
                    for _job, outcome in pool.poll(timeout=None):
                        handle(outcome)
                finished_cleanly = True
            finally:
                # Interrupted (Ctrl+C, an error): the running games stop
                # after their current move instead of being played out.
                pool.close(cancel=not finished_cleanly, wait=True)
        if pending:
            summary["stopped_early"] = True

    summary["wall_s"] = time.monotonic() - started
    if any(f["kind"] == "build_changed" for f in summary["failures"]):
        raise ConfigError(
            f"run {run_name!r} stopped: the engine binary changed while the batch was running "
            f"({summary['played']} games stored; run again to continue with a new run name, "
            "or allow the build change)"
        )
    return summary
