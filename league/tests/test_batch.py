"""Integration tests: batches in worker processes, resuming, measurement
helpers on real games."""

import json
import unittest

import common
from cec import measure, profiles
from cec.batch import check_jobs, job_seed, run_batch
from cec.config import ConfigError
from cec.seeds import derive_seed
from cec.store import Store


def make_jobs(count=6, mode="on_demand"):
    a = common.player(5)
    b = common.player(15)
    return measure.pair_jobs(
        "test/all5-all15", a, b, count, common.OPENINGS, 77, referee_mode=mode, base_budget=common.TEST_BUDGET
    )


def stored(db_path, run_name):
    """{job_id: (fingerprint, referee fingerprint, moves)} of a run."""
    with Store(db_path, readonly=True) as store:
        run_id = store.get_run(run_name)["id"]
        out = {}
        for game in store.games(run_id):
            moves = store.moves(game["id"])
            for move in moves:
                del move["game_id"]
            out[game["job_id"]] = (game["fingerprint"], game["referee_fingerprint"], game["result"], game["termination"], moves)
        return out


class JobListTest(unittest.TestCase):
    def test_pair_jobs(self):
        jobs = make_jobs(8)
        self.assertEqual(len(jobs), 8)
        self.assertEqual(len({j["job_id"] for j in jobs}), 8)
        self.assertEqual(len({j["seed"] for j in jobs}), 8)
        for first, second in zip(jobs[0::2], jobs[1::2]):
            # One opening, colours swapped.
            self.assertEqual(first["opening"], second["opening"])
            self.assertEqual(first["white"], second["black"])
            self.assertEqual(first["black"], second["white"])
            self.assertEqual(first["meta"]["pair"], second["meta"]["pair"])
            self.assertEqual((first["meta"]["a"], second["meta"]["a"]), ("w", "b"))
        # Openings do not repeat before the whole set has been used.
        openings = [j["opening"]["fen"] for j in jobs[0::2]]
        self.assertEqual(len(set(openings)), len(common.OPENINGS))

    def test_extending_a_match_keeps_the_first_games(self):
        short = make_jobs(4)
        long = make_jobs(8)
        self.assertEqual(long[:4], short)
        tail = measure.pair_jobs(
            "test/all5-all15", common.player(5), common.player(15), 8, common.OPENINGS, 77,
            first_game=4, referee_mode="on_demand", base_budget=common.TEST_BUDGET,
        )
        self.assertEqual(tail, long[4:])

    def test_seeds_depend_on_run_seed_purpose_and_index_only(self):
        jobs = make_jobs(4)
        self.assertEqual(jobs[3]["seed"], derive_seed(77, "test/all5-all15", 3))
        self.assertEqual(job_seed(77, "test/all5-all15", 3), jobs[3]["seed"])
        self.assertNotEqual(job_seed(78, "test/all5-all15", 3), jobs[3]["seed"])

    def test_jobs_without_seed_get_one_from_the_run_seed(self):
        from cec.batch import job_seed as seed_of

        self.assertEqual(seed_of(5, "purpose", "job/1"), derive_seed(5, "purpose", "job/1"))
        self.assertNotEqual(seed_of(5, "purpose", "job/1"), seed_of(5, "purpose", "job/2"))

    def test_check_jobs(self):
        check_jobs(make_jobs(4))
        with self.assertRaises(ConfigError):
            check_jobs(make_jobs(2) + make_jobs(2))
        with self.assertRaises(ConfigError):
            check_jobs([{"job_id": ""}])


@common.requires_engine
class BatchTest(common.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.config = common.make_config()

    def test_one_worker_and_three_workers_store_the_same_games(self):
        jobs = make_jobs(6, mode="every_move")
        one = run_batch(jobs, self.config, self.path("one.sqlite"), "run", workers=1)
        three = run_batch(jobs, self.config, self.path("three.sqlite"), "run", workers=3)
        self.assertEqual((one["played"], one["failed"], one["skipped"]), (6, 0, 0))
        self.assertEqual((three["played"], three["failed"], three["skipped"]), (6, 0, 0))
        a = stored(self.path("one.sqlite"), "run")
        b = stored(self.path("three.sqlite"), "run")
        self.assertEqual(sorted(a), sorted(j["job_id"] for j in jobs))
        self.assertEqual(a, b)

    def test_resume_skips_finished_games(self):
        jobs = make_jobs(6)
        db = self.path("resume.sqlite")
        seen = []
        first = run_batch(jobs[:2], self.config, db, "run", workers=1)
        self.assertEqual(first["played"], 2)
        second = run_batch(jobs, self.config, db, "run", workers=2, progress=lambda d, t, o: seen.append((d, t)))
        self.assertEqual((second["skipped"], second["played"]), (2, 4))
        self.assertEqual(sorted(seen), [(3, 6), (4, 6), (5, 6), (6, 6)])
        third = run_batch(jobs, self.config, db, "run", workers=2)
        self.assertEqual((third["skipped"], third["played"]), (6, 0))
        # The resumed run holds the same games as an uninterrupted one.
        run_batch(jobs, self.config, self.path("straight.sqlite"), "run", workers=1)
        self.assertEqual(stored(db, "run"), stored(self.path("straight.sqlite"), "run"))
        # Another run name in the same file starts from scratch.
        other = run_batch(jobs[:2], self.config, db, "other-run", workers=1)
        self.assertEqual((other["skipped"], other["played"]), (0, 2))

    def test_failed_jobs_are_reported_and_stay_unfinished(self):
        jobs = make_jobs(2)
        bad = dict(jobs[0], job_id="test/bad")
        bad["white"] = {"profile": profiles.make_profile("stranger", "no-such-family", 10)}
        db = self.path("fail.sqlite")
        summary = run_batch(jobs + [bad], self.config, db, "run", workers=2)
        self.assertEqual((summary["played"], summary["failed"]), (2, 1))
        self.assertEqual(summary["failures"][0]["kind"], "config")
        with Store(db, readonly=True) as store:
            run_id = store.get_run("run")["id"]
            self.assertEqual(len(store.failures(run_id)), 1)
            self.assertNotIn("test/bad", store.finished_job_ids(run_id))

    def test_build_change_stops_a_resumed_run(self):
        jobs = make_jobs(4)
        db = self.path("build.sqlite")
        run_batch(jobs[:2], self.config, db, "run", workers=1)
        with Store(db) as store:
            store.db.execute("UPDATE games SET engine_binary = 'another-binary'")
            store.db.commit()
        with self.assertRaises(ConfigError):
            run_batch(jobs, self.config, db, "run", workers=1)
        allowed = run_batch(jobs, self.config, db, "run", workers=1, allow_build_change=True)
        self.assertEqual(allowed["played"], 2)

    def test_seeds_are_filled_in_from_run_seed_and_job_id(self):
        jobs = make_jobs(2)
        for job in jobs:
            del job["seed"]
        db = self.path("seeds.sqlite")
        run_batch(jobs, self.config, db, "run", workers=1, run_seed=9, purpose="fill")
        with Store(db, readonly=True) as store:
            games = store.games(store.get_run("run")["id"])
        self.assertEqual(
            {g["job_id"]: g["seed"] for g in games},
            {job["job_id"]: derive_seed(9, "fill", job["job_id"]) for job in jobs},
        )
        self.assertTrue(all(g["cpu_ms"] is None or g["cpu_ms"] >= 0 for g in games))

    def test_binary_replaced_during_a_batch(self):
        from cec.batch import _play_job
        from cec.build import engine_build_info

        job = make_jobs(2)[0]
        build = engine_build_info(self.config.engine_path, self.config.root)
        self.assertTrue(_play_job(job, self.config, build)["ok"])
        stale = dict(build, binary_sha256="0" * 64)
        outcome = _play_job(job, self.config, stale)
        self.assertEqual((outcome["ok"], outcome["kind"]), (False, "build_changed"))
        # When the change is allowed the game is stored under the new build.
        allowed = _play_job(job, self.config, stale, allow_build_change=True)
        self.assertTrue(allowed["ok"])
        self.assertEqual(allowed["result"]["engine_build"]["binary_sha256"], build["binary_sha256"])

    def test_measurement_helpers_on_stored_games(self):
        jobs = make_jobs(6, mode="every_move")
        db = self.path("measure.sqlite")
        run_batch(jobs, self.config, db, "run", workers=3, run_seed=77, purpose="unit")
        with Store(db) as store:
            run = store.get_run("run")
            self.assertEqual((run["run_seed"], run["purpose"]), ("77", "unit"))
            self.assertEqual(json.loads(run["config_json"])["budget"]["base_budget"], common.TEST_BUDGET)
            run_id = run["id"]
            games = measure.match_games(store, run_id, "test/all5-all15")
            self.assertEqual(len(games), 6)
            clusters = measure.match_clusters(games)
            self.assertEqual([len(c) for c in clusters], [2, 2, 2])
            stats = measure.match_stats(store, run_id, "test/all5-all15")
            self.assertEqual(stats["games"], 6)
            self.assertEqual(stats["wins"] + stats["draws"] + stats["losses"], 6)
            # Player A has White in the "a" game of each pair and Black in "b".
            points = 0.0
            for game in games:
                a_white = game["job_id"].endswith("a")
                self.assertEqual(game["white_name"], "all5" if a_white else "all15")
                if game["result"] == "1/2-1/2":
                    points += 0.5
                elif (game["result"] == "1-0") == a_white:
                    points += 1.0
            self.assertEqual(stats["points"], points)
            self.assertEqual(measure.match_games(store, run_id, "test/other"), [])
            errors = measure.error_summary(store, run_id)
            self.assertEqual(sum(errors.values()), 0)
            self.assertEqual(sum(measure.termination_counts(games).values()), 6)
            for game in games:
                self.assertEqual(measure.check_bookkeeping(store, game), [])
            timing = measure.timing_summary(games)
            self.assertEqual(timing["games"], 6)
            self.assertGreater(timing["player_nodes"], 0)
            self.assertGreater(timing["referee_nodes"], 0)
            # A tampered record is caught by the bookkeeping check.
            victim = games[0]
            store.db.execute("UPDATE moves SET nodes = nodes + 5 WHERE game_id = ? AND ply = 3", (victim["id"],))
            store.db.commit()
            violations = measure.check_bookkeeping(store, victim)
            self.assertTrue(any("ply 3" in v for v in violations), violations)
            store.db.execute("UPDATE moves SET nodes = 99999999 WHERE game_id = ? AND ply = 4", (victim["id"],))
            store.db.commit()
            violations = measure.check_bookkeeping(store, victim)
            self.assertTrue(any("ply 4" in v and "remaining" in v for v in violations), violations)


if __name__ == "__main__":
    unittest.main()
