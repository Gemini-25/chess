"""Tests: schema version 3 (explicit upgrade, move_lines) and the runner's
record_lines (same games, same fingerprints, the last line is the move's)."""

import sqlite3
import unittest

import common
from cec import game as game_mod
from cec import store as store_mod
from cec.config import Config
from cec.store import Store, StoreError
from test_store import sample_result

V3_TABLES = {"move_lines", "ex_leagues", "ex_players", "ex_matches", "bc_meta", "bc_state", "bc_games", "bc_log",
             "derived_events", "commentary", "ch_games"}


def make_v2(path):
    db = sqlite3.connect(path)
    db.executescript(store_mod.SCHEMA)
    db.execute("INSERT INTO meta (key, value) VALUES ('schema_version', '2')")
    db.commit()
    db.close()


def tables(path):
    db = sqlite3.connect(path)
    try:
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        version = db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
        return names, int(version)
    finally:
        db.close()


def with_lines(result):
    for move in result["moves"]:
        move["lines"] = [
            {"depth": 1, "score_cp": 5, "score_mate": None, "nodes": 10, "pv": "e2e4"},
            {"depth": move["depth"], "score_cp": move["score_cp"], "score_mate": None, "nodes": move["nodes"],
             "pv": move["pv"]},
        ]
    return result


class SchemaV3Test(common.TempDirTestCase):
    def setUp(self):
        super().setUp()
        self.config = Config.load()

    def test_new_file_is_version_3(self):
        with Store(self.path("n.sqlite")) as store:
            self.assertEqual(store.version, 3)
        names, version = tables(self.path("n.sqlite"))
        self.assertEqual(version, 3)
        self.assertTrue(V3_TABLES <= names)

    def test_version_2_stays_2_without_upgrade(self):
        path = self.path("v2.sqlite")
        make_v2(path)
        with Store(path) as store:
            self.assertEqual(store.version, 2)
            run_id = store.ensure_run("r", self.config)
            game_id = store.save_game(run_id, with_lines(sample_result()))
            loaded = store.load_game(game_id)
            self.assertNotIn("lines", loaded["moves"][0])
        names, version = tables(path)
        self.assertEqual(version, 2)
        self.assertFalse(V3_TABLES & names)
        with Store(path, readonly=True) as store:
            self.assertEqual(store.move_lines(game_id), {})

    def test_upgrade_adds_tables_and_keeps_games(self):
        path = self.path("up.sqlite")
        make_v2(path)
        with Store(path) as store:
            run_id = store.ensure_run("r", self.config)
            old_id = store.save_game(run_id, sample_result("old"))
        with Store(path, upgrade=True) as store:
            self.assertEqual(store.version, 3)
            self.assertEqual(store.load_game(old_id)["job_id"], "old")
            new_id = store.save_game(run_id, with_lines(sample_result("new")))
            lines = store.move_lines(new_id)
            self.assertEqual(sorted(lines), [1, 2, 3, 4])
            self.assertEqual(lines[3][-1]["nodes"], 3000)
            loaded = store.load_game(new_id)
            self.assertEqual(loaded["moves"][2]["lines"][-1]["pv"], loaded["moves"][2]["pv"])
        names, version = tables(path)
        self.assertEqual(version, 3)
        self.assertTrue(V3_TABLES <= names)

    def test_other_versions_are_refused(self):
        for version in ("1", "4", "999"):
            path = self.path(f"v{version}.sqlite")
            make_v2(path)
            db = sqlite3.connect(path)
            db.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (version,))
            db.commit()
            db.close()
            with self.assertRaises(StoreError):
                Store(path, upgrade=True)
            names, stored = tables(path)
            self.assertEqual(stored, int(version))
            self.assertFalse(V3_TABLES & names)

    def test_normalize_job_passes_record_lines_outside_the_hash(self):
        job = common.make_job()
        plain = game_mod.normalize_job(job, self.config)
        lines = game_mod.normalize_job(dict(job, record_lines=True), self.config)
        self.assertFalse(plain["record_lines"])
        self.assertTrue(lines["record_lines"])
        self.assertEqual(game_mod.job_hash(plain, self.config), game_mod.job_hash(lines, self.config))


@common.requires_engine
class RecordLinesTest(common.TempDirTestCase):
    def test_same_game_and_last_line_is_the_move(self):
        config = common.make_config()
        job = common.make_job("lines", seed=11)
        plain = game_mod.play_game(job, config)
        lined = game_mod.play_game(dict(job, record_lines=True), config)
        for key in ("fingerprint", "player_fingerprint", "referee_fingerprint", "job_hash", "result", "plies"):
            self.assertEqual(plain[key], lined[key], key)
        self.assertNotIn("lines", plain["moves"][0])
        searched = 0
        for move in lined["moves"]:
            lines = move["lines"]
            self.assertTrue(1 <= len(lines) <= 32)
            last = lines[-1]
            self.assertEqual(last["nodes"], move["nodes"])
            self.assertEqual(last["depth"], move["depth"])
            self.assertEqual(last["score_cp"], move["score_cp"])
            self.assertEqual(last["score_mate"], move["score_mate"])
            self.assertTrue(move["pv"].startswith(last["pv"]))
            self.assertEqual(last["pv"].split()[0], move["move"])
            nodes = [line["nodes"] for line in lines]
            self.assertEqual(nodes, sorted(nodes))
            if len(lines) > 1:
                searched += 1
        self.assertGreater(searched, 0)
        with Store(self.path("l.sqlite")) as store:
            run_id = store.ensure_run("r", config)
            game_id = store.save_game(run_id, lined)
            loaded = store.load_game(game_id)
            self.assertEqual([m.get("lines") for m in loaded["moves"]], [m["lines"] for m in lined["moves"]])


if __name__ == "__main__":
    unittest.main()
