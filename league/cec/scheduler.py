"""Computing for the spectator (and for the headless runs of milestone 4).

The scheduler feeds jobs to a pool in the order it is given, never more
than the pool's workers at a time, so that when the wanted list changes (the
broadcast moved on, the mode changed) no far job is already queued
(docs/m5-spectator.md 6.5). It does not decide what is wanted: the
broadcast room gives it the jobs inside its gate.

- A game whose referee failed twice (`GameAborted`, kind "aborted") is
  played once more after `retry_delay_s`; a second failure leaves it failed
  until `retry_failed()`.
- A job that cannot be played (kind "config" or "exception") is failed.
- A changed engine binary (kind "build_changed") or a pool that keeps
  breaking stops all computing (`stop_reason`).
- After `close()` finished games are dropped: a game interrupted by the
  shutdown is played again from the start next time (same seed, same game).

The pool is anything with `submit(job)`, `poll(timeout)`, `in_flight`,
`workers` and `close(cancel, wait)` (`batch.JobPool`, or a fake in tests).
"""

import time

from .batch import PoolBroken


class Scheduler:
    def __init__(self, pool, retry_delay_s=10.0, clock=time.monotonic, extra_fields=None):
        self.pool = pool
        self.retry_delay_s = float(retry_delay_s)
        self.clock = clock
        # Fields added to every submitted job (the room adds record_lines).
        self.extra_fields = dict(extra_fields or {})
        self.wanted = []
        self.done = set()
        self.running = {}
        self.failed = {}
        self.retry_at = {}
        self.aborts = {}
        self.stop_reason = None
        # "pool_broken" (retry can start again), "build_changed" or
        # "profile_hash" (only a new league helps).
        self.stop_kind = None
        self.closed = False
        self.paused = False
        self._rebuilds_seen = 0
        self._reports = []

    # -- what to compute -------------------------------------------------------

    def mark_done(self, job_ids):
        """Jobs whose games are already stored (found when resuming)."""
        self.done.update(job_ids)

    def want(self, jobs):
        """The jobs to compute, in order (replaces the previous list)."""
        self.wanted = list(jobs)

    def is_done(self, job_id):
        return job_id in self.done

    def pending_ids(self):
        return [job["job_id"] for job in self.wanted if job["job_id"] not in self.done]

    # -- the loop -------------------------------------------------------------

    def pump(self, timeout=0.0):
        """Collects finished games and submits wanted jobs. Returns the
        successful (job, outcome) pairs; failures are kept here."""
        if self.closed:
            return []
        out = []
        try:
            finished = self.pool.poll(timeout)
        except PoolBroken as exc:
            self.stop(str(exc), "pool_broken")
            finished = []
            self.running.clear()
        rebuilds = getattr(self.pool, "rebuilds", 0)
        if rebuilds > self._rebuilds_seen:
            self._reports.append(
                f"a worker process died ({rebuilds - self._rebuilds_seen} time(s)); its games are played again"
            )
            self._rebuilds_seen = rebuilds
        now = self.clock()
        for job, outcome in finished:
            job_id = job["job_id"]
            self.running.pop(job_id, None)
            if outcome.get("ok"):
                self.done.add(job_id)
                self.failed.pop(job_id, None)
                out.append((job, outcome))
                continue
            kind = outcome.get("kind")
            if kind == "cancelled":
                continue
            if kind == "build_changed":
                self.stop("the engine binary changed while games were computed; restart with --new",
                          "build_changed")
                self.failed[job_id] = outcome
                continue
            if kind == "aborted":
                self.aborts[job_id] = self.aborts.get(job_id, 0) + 1
                if self.aborts[job_id] < 2:
                    self.retry_at[job_id] = now + self.retry_delay_s
                    continue
            self.failed[job_id] = outcome
            self.retry_at.pop(job_id, None)
        self._submit(now)
        return out

    def _submit(self, now):
        if self.stop_reason is not None or self.paused or self.closed:
            return
        for job in self.wanted:
            if self.pool.in_flight >= self.pool.workers:
                break
            job_id = job["job_id"]
            if job_id in self.done or job_id in self.running or job_id in self.failed:
                continue
            due = self.retry_at.get(job_id)
            if due is not None and due > now:
                continue
            self.retry_at.pop(job_id, None)
            sent = dict(job)
            sent.update(self.extra_fields)
            self.pool.submit(sent)
            self.running[job_id] = job

    def stop(self, reason, kind):
        """Stops all computing (reported once through `take_reports`)."""
        if self.stop_reason is None:
            self._reports.append(f"error: computing stopped: {reason}")
        self.stop_reason = reason
        self.stop_kind = kind

    def take_reports(self):
        """Terminal lines about computing problems since the last call
        (counts and causes only, never a game: 6.10)."""
        out, self._reports = self._reports, []
        return out

    def next_retry_in(self):
        """Seconds until the next delayed retry is due (None: none)."""
        if not self.retry_at:
            return None
        return max(0.0, min(self.retry_at.values()) - self.clock())

    def retry_failed(self):
        """Plays the failed games again and, after a pool that broke too
        often, starts computing again (the "다시 시도" button). A changed
        engine binary or a profile mismatch stays stopped: only a new league
        helps."""
        for job_id in list(self.failed):
            if self.failed[job_id].get("kind") == "build_changed":
                continue
            del self.failed[job_id]
            self.aborts.pop(job_id, None)
        if self.stop_kind == "pool_broken" and not self.closed:
            reopen = getattr(self.pool, "reopen", None)
            if reopen is None or reopen():
                self.stop_reason = None
                self.stop_kind = None
                self._reports.append("computing starts again (retry)")
        self._submit(self.clock())

    def retryable(self):
        """Whether "다시 시도" can help."""
        if self.stop_kind in ("build_changed", "profile_hash"):
            return False
        return bool(self.failed) or self.stop_kind == "pool_broken"

    # -- reporting -------------------------------------------------------------

    def progress(self, job_ids):
        """(computed, total) of `job_ids` (counts only)."""
        job_ids = list(job_ids)
        return sum(1 for job_id in job_ids if job_id in self.done), len(job_ids)

    def failed_count(self, job_ids=None):
        if job_ids is None:
            return len(self.failed)
        return sum(1 for job_id in job_ids if job_id in self.failed)

    def close(self, cancel=True, wait=False):
        self.closed = True
        self.pool.close(cancel=cancel, wait=wait)
