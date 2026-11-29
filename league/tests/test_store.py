"""Unit tests: SQLite storage round trips."""

import os
import sqlite3
import unittest

import common
from cec import profiles
from cec.config import Config
from cec.store import SCHEMA_VERSION, Store, StoreError


def sample_result(job_id="g1", result="1-0"):
    white = profiles.make_profile("white-player", "alphabeta", 10)
    black = profiles.make_profile("black-player", "alphabeta", 15)
    referee = profiles.make_profile("referee", "alphabeta", 20, referee=True)
    moves = []
    for ply in range(1, 5):
        moves.append(
            {
                "ply": ply,
                "side": "w" if ply % 2 else "b",
                "move": ["e2e4", "e7e5", "g1f3", "b8c6"][ply - 1],
                "san": ["e4", "e5", "Nf3", "Nc6"][ply - 1],
                "fen": f"fen-after-{ply}",
                "white_cp": 20 + ply,
                "black_cp": None if ply == 1 else 15,
                "score_cp": 20 + ply,
                "score_mate": None,
                "depth": 5,
                "nodes": 1000 * ply,
                "pv": "e2e4 e7e5",
                "remaining_before": 60000,
                "remaining": 60000 - 1000 * ply,
                "book": 1 if ply == 1 else 0,
                "realnodes": 16000 if ply == 1 else None,
                "ref_cp": 30,
                "ref_mate": None,
                "ref_depth": 7,
                "ref_nodes": 16000,
                "ref_best": "g8f6",
                "ref_pv": "g8f6 b1c3",
                "loss_cp": 0 if ply != 3 else 42,
                "extras": {"family": "alphabeta"},
            }
        )
    return {
        "job_id": job_id,
        "meta": {"match": "m", "pair": 0, "a": "w"},
        "white_name": "white-player",
        "black_name": "black-player",
        "white_hash": profiles.profile_hash(white),
        "black_hash": profiles.profile_hash(black),
        "white_identity": white,
        "black_identity": black,
        "white_kind": "cec",
        "black_kind": "cec",
        "opening_fen": "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
        "opening_id": 17,
        "prefix_moves": [],
        "seed": 9007199254740993123,
        "base_budget": 2000,
        "tournament_permille": 1000,
        "budgets": {
            "white": {"clock": "node_clock", "base": 60000, "inc": 1000},
            "black": {"clock": "node_clock", "base": 70980, "inc": 1183},
            "referee_nodes": 16000,
            "recheck_nodes": 128000,
        },
        "adjudication": {"resign_plies": 10, "max_plies": 500},
        "referee_mode": "every_move",
        "referee_hash": profiles.profile_hash(referee),
        "referee_profile": referee,
        "armageddon": False,
        "result": result,
        "winner": "w" if result == "1-0" else None,
        "termination": "adjudication_resign",
        "plies": 4,
        "start_fen": "start-fen",
        "start_ref_cp": 25,
        "moves": moves,
        "events": [
            {"ply": 3, "kind": "blunder", "side": "w", "confirmed": True, "data": {"loss_cp": 250}},
            {"ply": 2, "kind": "sacrifice", "side": "b", "confirmed": False, "data": {}},
        ],
        "errors": [{"attempt": 1, "ply": 2, "side": "b", "kind": "crash", "detail": "exit code 7"}],
        "adjudication_log": [{"ply": 4, "kind": "resign", "confirmed": True}],
        "attempts": 2,
        "engine_build": {"label": "abcdef123456+dirty", "dirty": True, "binary_sha256": "f" * 64},
        "white_nodes": 4000,
        "black_nodes": 6000,
        "referee_calls": 5,
        "referee_nodes_total": 80000,
        "fingerprint": "fp",
        "player_fingerprint": "pfp",
        "referee_fingerprint": "rfp",
        "started_at": "2026-11-29T00:00:00Z",
        "wall_ms": 321,
    }


class StoreTest(common.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.config = Config.load()
        self.db = self.path("league.sqlite")

    def test_schema_and_wal(self):
        with Store(self.db) as store:
            mode = store.db.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(mode.lower(), "wal")
            version = store.db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
            self.assertEqual(int(version), SCHEMA_VERSION)
            tables = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue(
            {"meta", "runs", "profiles", "openings", "games", "moves", "events", "errors", "failures"} <= tables
        )

    def test_game_round_trip(self):
        result = sample_result()
        with Store(self.db) as store:
            run_id = store.ensure_run("run-a", self.config, result["engine_build"], purpose="test", run_seed=7)
            game_id = store.save_game(run_id, result)
        with Store(self.db, readonly=True) as store:
            loaded = store.load_game(game_id)
            self.assertEqual(loaded["job_id"], "g1")
            self.assertEqual(loaded["seed"], result["seed"])
            self.assertEqual(loaded["result"], "1-0")
            self.assertEqual(loaded["termination"], "adjudication_resign")
            self.assertEqual(loaded["budgets"], result["budgets"])
            self.assertEqual(loaded["adjudication"], result["adjudication"])
            self.assertEqual(loaded["meta"], result["meta"])
            self.assertEqual(loaded["engine_build"], "abcdef123456+dirty")
            self.assertEqual(loaded["engine_dirty"], 1)
            self.assertEqual(loaded["attempts"], 2)
            self.assertEqual(loaded["white_base"], 60000)
            self.assertEqual(loaded["black_inc"], 1183)
            self.assertEqual(loaded["opening_id"], "17")
            self.assertEqual(len(loaded["moves"]), 4)
            for stored, original in zip(loaded["moves"], result["moves"]):
                for key, value in original.items():
                    if key == "remaining_before":
                        continue
                    self.assertEqual(stored[key], value, key)
            self.assertEqual(
                sorted((e["ply"], e["kind"], e["side"], e["confirmed"]) for e in loaded["events"]),
                [(2, "sacrifice", "b", False), (3, "blunder", "w", True)],
            )
            self.assertEqual(loaded["events"][1]["data"], {"loss_cp": 250})
            self.assertEqual(loaded["errors"], result["errors"])
            # Profiles can be found again by their hash.
            self.assertEqual(store.get_profile(result["white_hash"]), result["white_identity"])
            self.assertEqual(store.get_profile(result["referee_hash"])["referee"], True)
            self.assertIsNone(store.get_profile("0" * 64))

    def test_run_snapshot_and_resume_ids(self):
        with Store(self.db) as store:
            run_id = store.ensure_run("run-a", self.config, None, run_seed=1)
            self.assertEqual(store.ensure_run("run-a", self.config), run_id)
            other = store.ensure_run("run-b", self.config)
            self.assertNotEqual(other, run_id)
            store.save_game(run_id, sample_result("g1"))
            store.save_game(run_id, sample_result("g2", "1/2-1/2"))
            store.save_game(other, sample_result("g1"))
            self.assertEqual(store.finished_job_ids(run_id), {"g1", "g2"})
            self.assertEqual(store.finished_job_ids(other), {"g1"})
            self.assertEqual(store.run_names(), ["run-a", "run-b"])
            row = store.get_run("run-a")
            self.assertEqual(row["config_json"], self.config.snapshot())
            self.assertEqual(row["run_seed"], "1")
            self.assertEqual(store.run_binaries(run_id), {"f" * 64})
            draws = store.games(run_id, "result = ?", ("1/2-1/2",))
            self.assertEqual([g["job_id"] for g in draws], ["g2"])
            self.assertEqual(store.game_by_job(run_id, "g2")["result"], "1/2-1/2")
            self.assertIsNone(store.game_by_job(run_id, "nope"))

    def test_duplicate_job_is_rejected_atomically(self):
        with Store(self.db) as store:
            run_id = store.ensure_run("run-a", self.config)
            store.save_game(run_id, sample_result("g1"))
            with self.assertRaises(sqlite3.IntegrityError):
                store.save_game(run_id, sample_result("g1"))
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM games").fetchone()[0], 1)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM moves").fetchone()[0], 4)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)

    def test_events_and_errors_by_run(self):
        with Store(self.db) as store:
            run_id = store.ensure_run("run-a", self.config)
            store.save_game(run_id, sample_result("g1"))
            store.save_game(run_id, sample_result("g2"))
            self.assertEqual(len(store.events(run_id=run_id)), 4)
            errors = store.errors(run_id=run_id)
            self.assertEqual([e["kind"] for e in errors], ["crash", "crash"])
            self.assertEqual({e["job_id"] for e in errors}, {"g1", "g2"})
            store.save_failure(run_id, "g3", "aborted", "referee failed twice")
            self.assertEqual(store.failures(run_id)[0]["job_id"], "g3")
            self.assertNotIn("g3", store.finished_job_ids(run_id))

    def test_openings_round_trip(self):
        openings = [
            {"id": 0, "fen": "fen-a w", "moves": "e2e4 e7e5", "plies": 2, "ref_cp": 12},
            {"id": 1, "fen": "fen-b b", "moves": "d2d4 d7d5 c2c4", "plies": 3, "ref_cp": -8},
        ]
        with Store(self.db) as store:
            store.save_openings("provisional", openings)
            store.save_openings("provisional", openings)  # idempotent
            self.assertEqual(store.load_openings("provisional"), openings)
            self.assertEqual(store.load_openings("other"), [])

    def test_readonly_and_version_check(self):
        with self.assertRaises(StoreError):
            Store(self.path("missing.sqlite"), readonly=True)
        with Store(self.db) as store:
            store.db.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
            store.db.commit()
        with self.assertRaises(StoreError):
            Store(self.db)
        self.assertTrue(os.path.exists(self.db))


if __name__ == "__main__":
    unittest.main()
