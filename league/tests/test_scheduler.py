"""Unit tests: the scheduler (order, at most `workers` jobs out, retries,
stops) with a fake pool; the job pool's cancel signal with the engine."""

import threading
import unittest

import common
from cec.batch import JobPool, PoolBroken
from cec.build import engine_build_info
from cec.scheduler import Scheduler


class FakePool:
    def __init__(self, workers=2):
        self.workers = workers
        self.submitted = []
        self.running = {}
        self.finished = []
        self.max_seen = 0
        self.closed = None
        self.broken = False

    @property
    def in_flight(self):
        return len(self.running)

    def submit(self, job):
        self.submitted.append(job)
        self.running[job["job_id"]] = job
        self.max_seen = max(self.max_seen, len(self.running))

    def finish(self, job_id, outcome=None):
        job = self.running.pop(job_id)
        self.finished.append((job, outcome or {"ok": True, "job_id": job_id, "result": {"job_id": job_id}}))

    def poll(self, timeout=0):
        if self.broken:
            raise PoolBroken("broken")
        out, self.finished = self.finished, []
        return out

    def close(self, cancel=False, wait=True):
        self.closed = (cancel, wait)


def jobs(*ids):
    return [{"job_id": i} for i in ids]


class SchedulerTest(unittest.TestCase):
    def test_order_and_limit(self):
        pool = FakePool(2)
        sched = Scheduler(pool, extra_fields={"record_lines": True})
        sched.want(jobs("a", "b", "c", "d"))
        sched.pump()
        self.assertEqual([j["job_id"] for j in pool.submitted], ["a", "b"])
        self.assertTrue(all(j["record_lines"] for j in pool.submitted))
        pool.finish("b")
        done = sched.pump()
        self.assertEqual([job["job_id"] for job, _ in done], ["b"])
        self.assertEqual([j["job_id"] for j in pool.submitted], ["a", "b", "c"])
        # A changed wanted list: nothing far is queued, running jobs stay.
        sched.want(jobs("x", "a"))
        pool.finish("c")
        sched.pump()
        self.assertEqual([j["job_id"] for j in pool.submitted], ["a", "b", "c", "x"])
        self.assertEqual(pool.max_seen, 2)
        self.assertEqual(sched.progress(["a", "b", "c", "x"]), (2, 4))

    def test_already_stored_jobs_are_not_played(self):
        pool = FakePool(2)
        sched = Scheduler(pool)
        sched.mark_done({"a"})
        sched.want(jobs("a", "b"))
        sched.pump()
        self.assertEqual([j["job_id"] for j in pool.submitted], ["b"])

    def test_aborted_games_are_retried_once_after_a_delay(self):
        now = [100.0]
        pool = FakePool(1)
        sched = Scheduler(pool, retry_delay_s=10, clock=lambda: now[0])
        sched.want(jobs("a"))
        sched.pump()
        pool.finish("a", {"ok": False, "kind": "aborted", "detail": "referee"})
        sched.pump()
        self.assertEqual(len(pool.submitted), 1)
        self.assertAlmostEqual(sched.next_retry_in(), 10.0)
        now[0] += 9
        sched.pump()
        self.assertEqual(len(pool.submitted), 1)
        now[0] += 1.5
        sched.pump()
        self.assertEqual(len(pool.submitted), 2)
        pool.finish("a", {"ok": False, "kind": "aborted", "detail": "referee"})
        sched.pump()
        self.assertEqual(sched.failed_count(), 1)
        now[0] += 60
        sched.pump()
        self.assertEqual(len(pool.submitted), 2)  # failed: not again by itself
        sched.retry_failed()
        self.assertEqual(len(pool.submitted), 3)

    def test_unplayable_jobs_fail_at_once(self):
        pool = FakePool(1)
        sched = Scheduler(pool)
        sched.want(jobs("a", "b"))
        sched.pump()
        pool.finish("a", {"ok": False, "kind": "config", "detail": "bad profile"})
        sched.pump()
        self.assertEqual(sched.failed_count(["a", "b"]), 1)
        self.assertEqual([j["job_id"] for j in pool.submitted], ["a", "b"])

    def test_build_change_and_broken_pool_stop_computing(self):
        pool = FakePool(1)
        sched = Scheduler(pool)
        sched.want(jobs("a", "b"))
        sched.pump()
        pool.finish("a", {"ok": False, "kind": "build_changed", "detail": "x"})
        sched.pump()
        self.assertIsNotNone(sched.stop_reason)
        self.assertEqual(len(pool.submitted), 1)
        pool2 = FakePool(1)
        sched2 = Scheduler(pool2)
        sched2.want(jobs("a"))
        sched2.pump()
        pool2.broken = True
        sched2.pump()
        self.assertIsNotNone(sched2.stop_reason)

    def test_failures_are_reported_and_a_broken_pool_can_start_again(self):
        # Verification (robustness 6): nothing was printed and "다시 시도"
        # could not start computing again after the pool broke.
        pool = FakePool(1)
        pool.rebuilds = 0
        reopened = []
        pool.reopen = lambda: reopened.append(True) or True
        sched = Scheduler(pool)
        sched.want(jobs("a", "b"))
        sched.pump()
        pool.rebuilds = 1  # one worker died, the pool was made again
        sched.pump()
        self.assertTrue(any("worker process died" in line for line in sched.take_reports()))
        self.assertEqual(sched.take_reports(), [])
        pool.broken = True
        pool.running.clear()  # a broken pool forgets its jobs
        sched.pump()
        self.assertEqual(sched.stop_kind, "pool_broken")
        self.assertTrue(any("computing stopped" in line for line in sched.take_reports()))
        self.assertTrue(sched.retryable())
        pool.broken = False
        submitted = len(pool.submitted)
        sched.retry_failed()
        self.assertEqual(reopened, [True])
        self.assertIsNone(sched.stop_reason)
        self.assertGreater(len(pool.submitted), submitted)
        # a changed engine binary stays stopped
        pool2 = FakePool(1)
        sched2 = Scheduler(pool2)
        sched2.want(jobs("a", "b"))
        sched2.pump()
        pool2.finish("a", {"ok": False, "kind": "build_changed", "detail": "x"})
        sched2.pump()
        self.assertFalse(sched2.retryable())
        sched2.retry_failed()
        self.assertEqual(sched2.stop_kind, "build_changed")

    def test_results_after_close_are_dropped(self):
        pool = FakePool(1)
        sched = Scheduler(pool)
        sched.want(jobs("a"))
        sched.pump()
        sched.close(cancel=True, wait=False)
        self.assertEqual(pool.closed, (True, False))
        pool.finish("a")
        self.assertEqual(sched.pump(), [])
        self.assertNotIn("a", sched.done)

    def test_paused_submits_nothing(self):
        pool = FakePool(1)
        sched = Scheduler(pool)
        sched.paused = True
        sched.want(jobs("a"))
        sched.pump()
        self.assertEqual(pool.submitted, [])


@common.requires_engine
class JobPoolTest(common.TempDirTestCase):
    def test_a_game_and_the_cancel_signal(self):
        config = common.make_config()
        build = engine_build_info(config.engine_path, config.root)
        woken = threading.Event()
        pool = JobPool(2, config, build, on_done=woken.set)
        try:
            pool.submit(common.make_job("one", seed=3))
            out = pool.poll(timeout=120)
            while not out:
                out = pool.poll(timeout=120)
            job, outcome = out[0]
            self.assertTrue(outcome["ok"], outcome)
            self.assertEqual(job["job_id"], "one")
            self.assertTrue(woken.is_set())
            # A long game stops after its current move once cancelled.
            long_job = common.make_job("long", seed=4, base_budget=20000)
            pool.submit(long_job)
            import time

            time.sleep(1.0)
            pool.cancel()
            out = []
            deadline = time.monotonic() + 60
            while not out and time.monotonic() < deadline:
                out = pool.poll(timeout=5)
            self.assertEqual(out[0][1]["kind"], "cancelled")
        finally:
            pool.close(cancel=True, wait=True)


if __name__ == "__main__":
    unittest.main()
