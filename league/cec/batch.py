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


def _play_job(job, config, build, allow_build_change=False):
    """Worker entry point: never raises, always returns a small dict.

    The engine binary is hashed before and after the game: a game played
    while the binary was being replaced is not stored under the wrong build
    hash but reported as a failure (and played again on the next run).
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
        result = play_game(job, config, build)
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
    except Exception:  # noqa: BLE001 - a worker must report, not die
        return {"ok": False, "job_id": job_id, "kind": "exception", "detail": traceback.format_exc()}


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
            context = multiprocessing.get_context("spawn")
            executor = concurrent.futures.ProcessPoolExecutor(
                max_workers=workers, mp_context=context, initializer=watch_parent
            )
            active = set()
            try:
                while (pending or active) and not too_many_failures():
                    while pending and len(active) < workers * 2:
                        active.add(
                            executor.submit(_play_job, pending.popleft(), config, build, allow_build_change)
                        )
                    finished, active = concurrent.futures.wait(
                        active, return_when=concurrent.futures.FIRST_COMPLETED
                    )
                    for future in finished:
                        handle(future.result())
            finally:
                for future in active:
                    future.cancel()
                executor.shutdown(wait=True, cancel_futures=True)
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
