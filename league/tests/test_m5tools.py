"""Milestone 5 measurement tools and options: tools/m5_events.py (commentary
events per kind, the no-repeat rule), tools/m5_sfcheck.py (Stockfish
direction check) and `watch --exit-when-done` (docs/m5-spectator.md 16.1).

Everything runs on small synthetic databases (the --quick exhibition league
with made-up games, spectator.py): no engine, no Stockfish, no python-chess.
A fake UCI engine stands in for Stockfish; the one test with the real
Stockfish is skipped when it is not installed.
"""

import contextlib
import io
import os
import shutil
import socket
import sqlite3
import sys
import textwrap
import threading
import unittest

import common
import spectator as sp
from cec.broadcast.room import Room  # noqa: F401  (import check: the room module loads)

TOOLS = os.path.join(os.path.dirname(common.LEAGUE), "tools")
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)

import m5_events  # noqa: E402
import m5_sfcheck  # noqa: E402


def fen_for(opening_fen, number, ply, side):
    """A distinct FEN per game and ply (the halfmove field carries the game
    number, the move field the ply), so a fake evaluator can tell them apart."""
    placement = opening_fen.split()[0]
    to_move = "b" if side == "w" else "w"
    return f"{placement} {to_move} - - {number} {ply}"


class CraftedScheduler(sp.FakeScheduler):
    """FakeScheduler whose games carry runner events and the stored values
    the derived kinds are made from:

    every game  a confirmed blunder of White at ply 9 and, in every third
                game, a confirmed sacrifice of Black at ply 6 (quiet at 8);
    game 1      an unconfirmed blunder candidate that the re-check cleared
                (a brilliancy) and a budget crisis of White at ply 11;
    game 2      a dream at ply 7."""

    def __init__(self, source):
        super().__init__(source, plies=lambda job: 14)
        self.number = 0

    def compute(self, job_ids=None):
        for job_id in list(job_ids if job_ids is not None else self.wanted):
            if job_id in self.done or job_id not in getattr(self, "_jobs", {}):
                continue
            job = self._jobs[job_id]
            self.number += 1
            n = self.number
            events = [{"ply": 9, "kind": "blunder", "side": "w", "confirmed": True,
                       "data": {"loss_cp": 240, "before_cp": 29, "after_cp": -211, "rechecked": True,
                                "recheck_loss_cp": 250}}]
            if n % 3 == 0:
                events.append({"ply": 6, "kind": "sacrifice", "side": "b", "confirmed": True,
                               "data": {"material_drop": 3, "before_cp": 26, "after_cp": 28, "quiet_before_ply": 5,
                                        "quiet_after_ply": 8, "rechecked": True}})
            if n == 1:
                events.append({"ply": 12, "kind": "blunder", "side": "b", "confirmed": False,
                               "data": {"loss_cp": 220, "before_cp": 31, "after_cp": 251, "rechecked": True,
                                        "recheck_loss_cp": -4}})
            result = sp.synthetic_result(self.source, job, 14, "1-0", events=events)
            for move in result["moves"]:
                move["fen"] = fen_for(job["opening"]["fen"], n, move["ply"], move["side"])
            if n == 1:
                result["moves"][10]["remaining"] = 100
            if n == 2:
                result["moves"][6].update(white_cp=150, black_cp=-130)
            self.ready.append((job, {"ok": True, "result": result}))
            self.done.add(job_id)


def finished_league(db, build=sp.BUILD, scheduler=None):
    """A --quick league played to the end in the fast mode with made-up
    games; returns the source (the writer is closed)."""
    writer, source, _ = sp.make_league(db, build=build)
    sched = scheduler(source) if scheduler else sp.FakeScheduler(source)
    room, _w, _s, sched, hub, clk = sp.make_room(None, scheduler=sched, writer_source=(writer, source), mode="fast")
    room.command("start")
    for _ in range(400):
        room.step(clk.advance(0.1))
        if room.finished:
            break
    assert room.finished, "the synthetic league did not finish"
    room.stop()
    writer.flush()
    writer.close()
    return source


# -- tools/m5_events.py ------------------------------------------------------------------------


class EventsToolTest(common.TempDirTestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        cls._shared = tempfile.TemporaryDirectory(prefix="cec-m5tools-")
        cls.db = os.path.join(cls._shared.name, "events.sqlite")
        finished_league(cls.db, scheduler=CraftedScheduler)

    @classmethod
    def tearDownClass(cls):
        cls._shared.cleanup()

    def copy(self, name):
        path = self.path(name)
        shutil.copyfile(self.db, path)
        return path

    def test_counts_and_checks_of_a_finished_league(self):
        summary = m5_events.summarize(self.db, expect=("blunder", "sacrifice", "brilliancy", "dream",
                                                       "budget_crisis"))
        self.assertEqual(summary["games"], 60)
        self.assertEqual(summary["league"]["planned_games"], 60)
        self.assertEqual(summary["failures"], [])
        kinds = summary["kinds"]
        self.assertEqual(kinds["blunder"]["count"], 60)  # the unconfirmed candidate is not counted
        self.assertEqual(kinds["sacrifice"]["count"], 20)
        self.assertEqual(kinds["brilliancy"]["count"], 1)
        self.assertEqual(kinds["dream"]["count"], 1)
        self.assertEqual(kinds["budget_crisis"]["count"], 1)
        self.assertEqual(summary["candidates"]["blunder"], 1)
        self.assertAlmostEqual(kinds["blunder"]["rate"], 1.0)
        self.assertAlmostEqual(kinds["sacrifice"]["share"], 20 / 60)
        self.assertEqual(sum(kinds["blunder"]["by_division"].values()), 60)
        self.assertEqual(kinds["blunder"]["lines"], 60)
        self.assertIn("reversal", summary["zero"])
        self.assertEqual(summary["checks"]["regenerated"]["checked"], 60)
        self.assertEqual(summary["checks"]["skipped"]["count"], 0)
        self.assertEqual(summary["pending"], [])
        text = "\n".join(m5_events.report_lines(summary))
        self.assertIn("## 종류별 횟수", text)
        self.assertIn("| 블런더 (`blunder`) | 60 | 1.000 | 60 |", text)
        self.assertIn("결과: 모든 검사 통과", text)

    def test_main_writes_the_report_and_fails_on_missing_expected_kinds(self):
        report = self.path("out/events.md")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = m5_events.main(["--db", self.db, "--report", report, "--json", self.path("e.json"),
                                   "--expect", "blunder,sacrifice"])
        self.assertEqual(code, 0, out.getvalue())
        with open(report, encoding="utf-8") as handle:
            self.assertIn("# 해설 이벤트 집계", handle.read())
        with contextlib.redirect_stdout(io.StringIO()):
            # A --quick league expects no kind by default; asked for, reversal is missing.
            self.assertEqual(m5_events.main(["--db", self.db, "--no-regenerate"]), 0)
            self.assertEqual(m5_events.main(["--db", self.db, "--no-regenerate", "--expect", "reversal"]), 1)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(m5_events.main(["--db", self.db, "--expect", "nonsense"]), 2)

    def test_default_expectation_follows_the_league_variant(self):
        self.assertEqual(m5_events.default_expect({"definition": {"variant": "full"}}), m5_events.EXPECTED)
        self.assertEqual(m5_events.default_expect({"definition": {"variant": "quick"}}), ())
        self.assertEqual(m5_events.default_expect({"definition": {"variant": "div1"}}), ())
        self.assertEqual(m5_events.summarize(self.db, do_regenerate=False)["checks"]["expected_kinds"]["expected"], [])

    def test_a_repeated_phrase_fails(self):
        db = self.copy("repeat.sqlite")
        con = sqlite3.connect(db)
        try:
            game_id, seq = con.execute("SELECT game_id, MAX(seq) FROM commentary GROUP BY game_id LIMIT 1").fetchone()
            con.execute(
                "INSERT INTO commentary (game_id, seq, ply, at_ply, after_end, kind, side, template, text, data_json) "
                "SELECT game_id, ?, ply, at_ply, after_end, kind, side, template, text, data_json FROM commentary "
                "WHERE game_id = ? AND seq = 0", (seq + 1, game_id))
            con.commit()
        finally:
            con.close()
        summary = m5_events.summarize(db, expect=())
        self.assertIn("repeat_template", summary["failures"])
        self.assertIn("repeat_text", summary["failures"])
        self.assertIn("repeat_sentence", summary["failures"])
        self.assertIn("regenerated", summary["failures"])
        self.assertEqual(summary["checks"]["repeat_text"]["items"][0]["times"], 2)
        self.assertIn("실패", "\n".join(m5_events.report_lines(summary)))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m5_events.main(["--db", db, "--expect", ""]), 1)

    def test_a_sentence_shown_twice_fails(self):
        # Two different lines of one game sharing a sentence ("이제 약한 폰
        # 공략입니다." in plan.05 and plan.10 once): only the sentence check sees it.
        db = self.copy("sentence.sqlite")
        con = sqlite3.connect(db)
        try:
            game_id, text = con.execute("SELECT game_id, text FROM commentary WHERE seq = 0 LIMIT 1").fetchone()
            sentence = m5_events.sentences_of(text)[-1]
            con.execute("UPDATE commentary SET text = ? || text WHERE game_id = ? AND seq = 1",
                        (sentence + " ", game_id))
            con.commit()
        finally:
            con.close()
        summary = m5_events.summarize(db, expect=(), do_regenerate=False)
        self.assertEqual(summary["failures"], ["repeat_sentence"])
        self.assertEqual(summary["checks"]["repeat_sentence"]["items"][0]["value"], sentence)
        self.assertEqual(m5_events.sentences_of("가입니다. 나는 다릅니다! 누가 맞을까요?"),
                         ["가입니다.", "나는 다릅니다!", "누가 맞을까요?"])

    def test_lines_of_other_templates_fail_until_remade(self):
        db = self.copy("stale.sqlite")
        con = sqlite3.connect(db)
        try:
            game_id = con.execute("SELECT MIN(game_id) FROM commentary").fetchone()[0]
            con.execute("UPDATE commentary SET data_json = json_set(data_json, '$.templates', 'old0123456789ab') "
                        "WHERE game_id = ?", (game_id,))
            con.commit()
        finally:
            con.close()
        summary = m5_events.summarize(db, expect=())
        self.assertEqual(summary["failures"], ["regenerated"])
        check = summary["checks"]["regenerated"]
        self.assertEqual((check["stale"], check["count"], check["items"]), (1, 1, []))  # events still match
        self.assertIn("old0123456789ab", summary["templates"]["stored"])
        self.assertIn("다른 템플릿 파일", "\n".join(m5_events.report_lines(summary)))
        remade = self.path("remade.sqlite")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(m5_events.main(["--db", db, "--remake", remade, "--expect", ""]), 0, out.getvalue())
        self.assertIn("remade the commentary of 60 games", out.getvalue())
        summary = m5_events.summarize(remade, expect=())
        self.assertEqual(summary["failures"], [])
        self.assertEqual(summary["templates"]["stored"], [summary["templates"]["current"]])
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
            m5_events.main(["--db", db, "--remake", remade])  # never over an existing file
        self.assertEqual(m5_events.summarize(db, expect=())["checks"]["regenerated"]["stale"], 1)  # source untouched

    def test_an_unfinished_broadcast_needs_spoilers(self):
        db = self.copy("live.sqlite")
        con = sqlite3.connect(db)
        try:
            con.execute("UPDATE bc_state SET phase = 'live'")
            con.commit()
        finally:
            con.close()
        self.assertIsNone(m5_events.spoiler_guard(self.db))  # finished
        self.assertIn("--spoilers", m5_events.spoiler_guard(db))
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(m5_events.main(["--db", db, "--no-regenerate"]), 2)
        self.assertIn("not finished", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(m5_events.main(["--db", db, "--no-regenerate", "--spoilers"]), 0)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(m5_sfcheck.main(["--db", db, "--stockfish", sys.executable]), 2)

    def test_a_league_without_games(self):
        db = self.copy("empty.sqlite")
        con = sqlite3.connect(db)
        try:
            con.execute("DELETE FROM games")
            con.commit()
        finally:
            con.close()
        summary = m5_events.summarize(db, expect=())
        self.assertEqual((summary["games"], summary["regenerate"]), (0, "no games"))
        text = "\n".join(m5_events.report_lines(summary))
        self.assertIn("| 하지 않음 | - | 판 없음 |", text)
        self.assertNotIn("--no-regenerate", text)

    def test_a_game_without_lines_fails_unless_it_waits_for_earlier_games(self):
        db = self.copy("missing.sqlite")
        con = sqlite3.connect(db)
        try:
            ids = {job: gid for gid, job in con.execute("SELECT id, job_id FROM games")}
            late = ids["s1/r05/d1/b1/g1"]
            con.execute("DELETE FROM commentary WHERE game_id = ?", (late,))
            con.execute("DELETE FROM derived_events WHERE game_id = ?", (late,))
            con.commit()
            summary = m5_events.summarize(db, expect=())
            self.assertEqual(summary["failures"], ["no_commentary"])
            self.assertEqual(summary["checks"]["no_commentary"]["items"], ["s1/r05/d1/b1/g1"])
            # Without game 1 every later game waits: not a failure, not compared.
            con.execute("DELETE FROM games WHERE job_id = 's1/r01/d1/b1/g1'")
            con.commit()
            summary = m5_events.summarize(db, expect=())
            self.assertEqual(summary["failures"], [])
            self.assertIn("s1/r05/d1/b1/g1", summary["pending"])
            self.assertEqual(summary["checks"]["regenerated"]["checked"], 0)
        finally:
            con.close()

    def test_not_a_broadcast_database(self):
        db = self.path("plain.sqlite")
        sqlite3.connect(db).close()
        with self.assertRaises(SystemExit):
            m5_events.summarize(db)
        with self.assertRaises(SystemExit):
            m5_events.summarize(self.path("missing.sqlite"))


# -- tools/m5_sfcheck.py -----------------------------------------------------------------------


class FakeEvaluator:
    """Side-to-move values from a function of the FEN."""

    version = "FakeFish"
    nodes = 1234
    threads = 1
    hash_mb = 16
    jobs = 1

    def __init__(self, value):
        self.value = value
        self.seen = []

    def evaluate_all(self, positions, progress=None):
        positions = list(dict.fromkeys(positions))
        self.seen.extend(positions)
        out = {pos: {"value": self.value(pos[0] if isinstance(pos, tuple) else pos), "bestmove": "e2e4", "depth": 3,
                     "nodes": 1, "mate": None, "ended_on_bound": False}
               for pos in positions}
        if progress:
            progress(len(out), len(out))
        return out


def _number_ply(fen):
    parts = fen.split()
    return int(parts[4]), int(parts[5])


class SfcheckLogicTest(unittest.TestCase):
    def case(self, kind, side="w", before="P w - - 0 1", later="P b - - 0 1"):
        return {"job_id": "g", "ply": 5, "kind": kind, "side": side, "fen_before": before, "fen_later": later}

    def test_blunder_direction(self):
        # before: White to move, +0.50; after: Black to move, Black sees +0.50 -> White -0.50: fell 1.00
        judged = m5_sfcheck.judge(self.case("blunder"), 50, 50)
        self.assertEqual((judged["sf_before"], judged["sf_later"], judged["diff"]), (50, -50, 100))
        self.assertTrue(judged["agrees"])  # exactly one pawn counts
        self.assertFalse(m5_sfcheck.judge(self.case("blunder"), 50, 49)["agrees"])
        # Black's blunder: the positions' sides to move are the other way round.
        black = self.case("blunder", "b", before="P b - - 0 1", later="P w - - 0 1")
        self.assertTrue(m5_sfcheck.judge(black, -20, 300)["agrees"])
        self.assertIsNone(m5_sfcheck.judge(self.case("blunder"), None, 10)["agrees"])

    def test_sacrifice_direction(self):
        # quiet point with White to move again: the value is White's own
        sac = self.case("sacrifice", later="P w - - 0 1")
        self.assertTrue(m5_sfcheck.judge(sac, 30, -70)["agrees"])  # fell exactly 1.00: not more
        self.assertFalse(m5_sfcheck.judge(sac, 30, -71)["agrees"])
        self.assertTrue(m5_sfcheck.judge(sac, 30, 400)["agrees"])  # rose
        other = self.case("sacrifice", later="P b - - 0 1")  # Black to move at the quiet point
        self.assertTrue(m5_sfcheck.judge(other, 30, -10)["agrees"])
        self.assertFalse(m5_sfcheck.judge(other, 30, 200)["agrees"])

    def test_mate_values(self):
        # Mated at the quiet point (the mover delivered mate): the mover gains.
        sac = self.case("sacrifice", later="P b - - 0 1")
        self.assertTrue(m5_sfcheck.judge(sac, 100, -32000)["agrees"])

    def test_cases_from_stored_rows(self):
        moves = {p: {"ply": p, "fen": f"F{p}", "san": f"S{p}", "move": "a2a3"} for p in range(1, 21)}
        case = m5_sfcheck.make_case("g", 1, "blunder", "w", {"before_cp": 10, "after_cp": -300}, "START", moves)
        self.assertEqual((case["fen_before"], case["fen_later"], case["san"]), ("START", "F1", "S1"))
        self.assertEqual((case["ref_before"], case["ref_after"]), (10, -300))
        self.assertEqual(case["pos_before"], ("START", "START", ()))
        self.assertEqual(case["pos_later"], ("F1", "START", ("a2a3",)))
        sac = m5_sfcheck.make_case("g", 8, "sacrifice", "b", {"quiet_after_ply": 12, "before_cp": -40,
                                                               "after_cp": 0}, "START", moves)
        self.assertEqual((sac["fen_before"], sac["fen_later"], sac["later_ply"]), ("F7", "F12", 12))
        self.assertEqual((sac["ref_before"], sac["ref_after"]), (40, 0))
        self.assertEqual(len(sac["pos_before"][2]), 7)
        self.assertEqual(len(sac["pos_later"][2]), 12)
        self.assertIsNone(m5_sfcheck.make_case("g", 30, "blunder", "w", {}, "START", moves))
        # A sacrifice without its quiet point is not judged at the move instead.
        self.assertIsNone(m5_sfcheck.make_case("g", 8, "sacrifice", "b", {"before_cp": 0}, "START", moves))
        # Without the history: the stored FEN alone.
        self.assertEqual(m5_sfcheck.position_of(sac["pos_later"], history=False), ("F12", None, ()))
        self.assertEqual(m5_sfcheck.position_of(sac["pos_later"]), sac["pos_later"])

    def test_sample_is_fixed_by_the_seed(self):
        pool = [{"job_id": f"g{i:03d}", "ply": i, "kind": "blunder"} for i in range(250)]
        first = m5_sfcheck.draw_sample(pool, 100, 7)
        self.assertEqual(first, m5_sfcheck.draw_sample(pool, 100, 7))
        self.assertNotEqual(first, m5_sfcheck.draw_sample(pool, 100, 8))
        self.assertEqual(len(first), 100)
        self.assertEqual(first, sorted(first, key=lambda c: c["ply"]))  # pool order
        self.assertEqual(m5_sfcheck.draw_sample(pool[:30], 100, 7), pool[:30])

    def test_tally_and_wilson(self):
        results = [{"kind": "blunder", "agrees": i < 60} for i in range(70)] + \
                  [{"kind": "sacrifice", "agrees": i < 30} for i in range(30)]
        summary = m5_sfcheck.tally(results, need=90, sample=100)
        self.assertEqual((summary["cases"], summary["agree"]), (100, 90))
        self.assertTrue(summary["passed"])
        low, high = summary["wilson"]
        self.assertAlmostEqual(low, 0.8256, places=3)
        self.assertAlmostEqual(high, 0.9448, places=3)
        self.assertEqual(summary["by_kind"]["blunder"], {"cases": 70, "agree": 60, "unknown": 0})
        self.assertFalse(m5_sfcheck.tally(results[:99], need=89, sample=100)["passed"])  # not a full sample
        # The default need is 90% of the sample, rounded up.
        self.assertEqual(m5_sfcheck.tally(results, sample=100)["need"], 90)
        self.assertEqual([m5_sfcheck.need_for(n) for n in (100, 200, 25, 10, 7)], [90, 180, 23, 9, 7])
        double = results + results
        self.assertTrue(m5_sfcheck.tally(double, sample=200)["passed"])  # 180 of 200
        half = [dict(r, agrees=r["agrees"] and i % 2 == 0) for i, r in enumerate(double)]
        self.assertFalse(m5_sfcheck.tally(half, sample=200)["passed"])  # 90 of 200 is not enough


class SfcheckRunTest(common.TempDirTestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile

        cls._shared = tempfile.TemporaryDirectory(prefix="cec-m5sf-")
        cls.db = os.path.join(cls._shared.name, "sf.sqlite")
        finished_league(cls.db, scheduler=CraftedScheduler)

    @classmethod
    def tearDownClass(cls):
        cls._shared.cleanup()

    def test_run_with_a_fake_evaluator(self):
        # Blunders (White, ply 9): White to move before at +0.30, then Black
        # to move at +2.00 (White -2.00): fell 2.30. In games 5 and 10 Black
        # is only at +0.40: fell 0.70, another direction.
        # Sacrifices (Black, ply 6): Black to move before at +0.25; at the
        # quiet point (after ply 8, White to move) White is at +0.10 (Black
        # fell 0.35), except in game 9 where White is at +1.50 (Black fell
        # 1.75, another direction). That position is also before the blunder.
        def value(fen):
            number, ply = _number_ply(fen)
            if ply == 8 and number % 3 == 0:
                return 150 if number == 9 else 10
            if ply == 8:
                return 30
            if ply == 9:
                return 40 if number in (5, 10) else 200
            if ply == 5:  # before the sacrifice: Black to move
                return 25
            return 0

        evaluator = FakeEvaluator(value)
        summary = m5_sfcheck.run(self.db, sample=100, seed=3, need=70, evaluator=evaluator, log=lambda text: None)
        self.assertEqual(summary["pool"], 80)  # 60 blunders and 20 sacrifices; the candidate is not drawn
        self.assertEqual(summary["pool_by_kind"], {"blunder": 60, "sacrifice": 20})
        self.assertEqual(summary["cases"], 80)
        self.assertEqual(summary["by_kind"]["blunder"]["agree"], 58)
        self.assertEqual(summary["by_kind"]["sacrifice"]["agree"], 19)
        self.assertFalse(summary["full_sample"])
        self.assertFalse(summary["passed"])
        disagree = sorted((r["job_id"], r["kind"]) for r in summary["results"] if not r["agrees"])
        self.assertEqual(len(disagree), 3)
        self.assertTrue(summary["history"])
        self.assertEqual(summary["dropped"], {"no_quiet_point": 0, "no_position": 0})
        self.assertEqual(summary["bound_endings"], 0)
        self.assertEqual(summary["blunders_by_sf_before"]["rest"], {"cases": 60, "agree": 58})
        self.assertTrue(all(len(p) == 3 and p[1] for p in evaluator.seen))  # start position and moves
        text = "\n".join(m5_sfcheck.report_lines(summary))
        self.assertIn("# 스톡피시 방향 검사", text)
        self.assertIn("## 다른 방향인 사례", text)
        self.assertIn("표본 부족", text)
        self.assertIn("`position fen 시작 moves …`", text)
        self.assertIn("`lowerbound`·`upperbound` 줄은 값으로 쓰지 않음", text)
        # A smaller sample is drawn by the seed and passes on its own terms.
        small = m5_sfcheck.run(self.db, sample=10, seed=3, need=7, evaluator=FakeEvaluator(value), log=lambda t: None)
        self.assertEqual(small["cases"], 10)
        self.assertTrue(small["full_sample"])
        self.assertEqual(small["passed"], small["agree"] >= 7)

    def test_events_that_cannot_be_judged_are_counted(self):
        db = self.path("drop.sqlite")
        shutil.copyfile(self.db, db)
        con = sqlite3.connect(db)
        try:
            con.execute("UPDATE events SET data_json = json_remove(data_json, '$.quiet_after_ply') WHERE id = "
                        "(SELECT MIN(id) FROM events WHERE kind = 'sacrifice' AND confirmed = 1)")
            con.execute("DELETE FROM moves WHERE ply = 9 AND game_id = (SELECT MIN(game_id) FROM moves)")
            con.commit()
        finally:
            con.close()
        summary = m5_sfcheck.run(db, sample=100, seed=3, evaluator=FakeEvaluator(lambda fen: 0), log=lambda t: None,
                                 history=False)
        self.assertEqual(summary["dropped"], {"no_quiet_point": 1, "no_position": 1})
        self.assertEqual(summary["pool"], 78)
        self.assertFalse(summary["history"])
        text = "\n".join(m5_sfcheck.report_lines(summary))
        self.assertIn("조용한 지점 없는 희생 1건, 포지션이 저장되지 않은 이벤트 1건", text)
        self.assertIn("저장된 FEN만", text)

    def test_main_without_stockfish(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = m5_sfcheck.main(["--db", self.db, "--stockfish", self.path("no-stockfish")])
        self.assertEqual(code, 2)
        self.assertIn("Stockfish not found", err.getvalue())


FAKE_UCI = textwrap.dedent('''
    import os
    import sys

    # One log per process: two processes run at once.
    log = open(f"{sys.argv[1]}.{os.getpid()}", "w", encoding="utf-8")
    fen = None
    for raw in sys.stdin:
        line = raw.strip()
        log.write(line + "\\n")
        log.flush()
        if line == "uci":
            print("id name FakeFish 1")
            print("option name Threads type spin default 1 min 1 max 8")
            print("option name Hash type spin default 16 min 1 max 1024")
            print("option name Clear Hash type button")
            print("option name UCI_LimitStrength type check default false")
            print("uciok")
        elif line == "isready":
            print("readyok")
        elif line.startswith("position fen "):
            fen = line[len("position fen "):]
        elif line.startswith("go nodes "):
            nodes = int(line.split()[2])
            half = int(fen.split()[4])
            if half == 98:
                print("info depth 0 score mate 0")
                print("bestmove (none)")
            elif half == 99:
                print(f"info depth 9 score mate 3 nodes {nodes} pv e2e4")
                print("bestmove e2e4")
            elif half == 7:
                print(f"info depth 6 score cp {half * 10 + 1} nodes {nodes // 2} pv e2e4")
                print(f"info depth 7 score cp 300 lowerbound nodes {nodes} pv e2e4")
                print("bestmove e2e4")
            else:
                print(f"info depth 5 score cp {half * 10} nodes {nodes // 2} pv d2d4")
                print(f"info depth 6 score cp {half * 10 + 1} nodes {nodes} pv e2e4 e7e5")
                print("bestmove e2e4 ponder e7e5")
        elif line == "quit":
            break
        sys.stdout.flush()
''')


class UciEvaluatorTest(common.TempDirTestCase):
    def test_values_nodes_and_fresh_games(self):
        script = self.path("fakefish.py")
        log = self.path("fakefish.log")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(FAKE_UCI)
        evaluator = m5_sfcheck.UciEvaluator([sys.executable, script, log], nodes=4321, jobs=2, timeout=20)
        self.addCleanup(evaluator.close)
        fens = [f"8/8/8/8/8/8/8/K6k w - - {half} 60" for half in (1, 2, 3, 4, 5, 98, 99)]
        out = evaluator.evaluate_all(fens + fens[:2])
        self.assertEqual(evaluator.version, "FakeFish 1")
        self.assertEqual(len(out), 7)
        self.assertEqual(evaluator.evaluations, 7)  # each distinct position once
        self.assertEqual([out[f]["value"] for f in fens[:5]], [11, 21, 31, 41, 51])  # the last info line
        self.assertEqual(out[fens[0]]["nodes"], 4321)
        self.assertEqual(out[fens[5]]["value"], -32000)  # mated: side to move lost
        self.assertEqual(out[fens[5]]["bestmove"], "(none)")
        self.assertEqual(out[fens[6]]["value"], 32000 - 3)
        self.assertEqual(out[fens[6]]["mate"], 3)
        self.assertFalse(out[fens[0]]["ended_on_bound"])
        # A bound line after the last exact one: the exact value, flagged.
        self.assertEqual(out[fens[4]]["value"], 51)
        bounded = f"8/8/8/8/8/8/8/K6k w - - 7 60"
        out = evaluator.evaluate_all([bounded])
        self.assertEqual(out[bounded]["value"], 71)
        self.assertTrue(out[bounded]["ended_on_bound"])
        # A position with its history goes as the start position and the moves.
        start = "8/8/8/8/8/8/8/K6k w - - 3 60"
        evaluator.evaluate_all([("ignored", start, ("a1a2", "h1h2"))])
        evaluator.close()
        logs = sorted(name for name in os.listdir(self.tmp) if name.startswith("fakefish.log."))
        self.assertIn(len(logs), (1, 2))  # at most --jobs processes
        gos = 0
        for name in logs:
            with open(self.path(name), encoding="utf-8") as handle:
                sent = handle.read().splitlines()
            self.assertEqual(sent[0], "uci")
            self.assertIn("setoption name Threads value 1", sent)
            self.assertIn("setoption name UCI_LimitStrength value false", sent)
            for index, line in enumerate(sent):
                if not line.startswith("go "):
                    continue
                gos += 1
                # Every evaluation starts a new game with a cleared hash.
                self.assertIn("ucinewgame", sent[index - 5:index])
                self.assertIn("setoption name Clear Hash", sent[index - 5:index])
                self.assertEqual(line, "go nodes 4321")
        self.assertEqual(gos, 9)
        sent = []
        for name in logs:
            with open(self.path(name), encoding="utf-8") as handle:
                sent += handle.read().splitlines()
        self.assertIn(f"position fen {start} moves a1a2 h1h2", sent)

    @unittest.skipUnless(os.access("/usr/games/stockfish", os.X_OK) or shutil.which("stockfish"),
                         "Stockfish is not installed")
    def test_real_stockfish_start_position(self):
        from cec.config import Config

        path = Config.load().stockfish_path
        if not os.access(path, os.X_OK):
            self.skipTest("the configured Stockfish is not installed")
        evaluator = m5_sfcheck.UciEvaluator([path], nodes=20000, jobs=1, timeout=60)
        self.addCleanup(evaluator.close)
        start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
        first = evaluator.evaluate(start)
        self.assertLess(abs(first["value"]), 100)
        self.assertEqual(evaluator.evaluate(start)["value"], first["value"])  # no hash carried over


# -- watch --exit-when-done --------------------------------------------------------------------


class ExitWhenDoneTest(common.TempDirTestCase):
    def test_option_and_rule(self):
        from cec.web import app

        parser = app.build_parser()
        self.assertIn("--exit-when-done", parser.format_help())
        self.assertTrue(app.should_exit_when_finished(parser.parse_args(["--exit-when-done"])))
        self.assertTrue(app.should_exit_when_finished(parser.parse_args(["--exit-after-round", "50"])))
        # A server somebody watches stays up after the last round (replays, standings).
        self.assertFalse(app.should_exit_when_finished(parser.parse_args([])))
        self.assertFalse(app.should_exit_when_finished(parser.parse_args(["--assume-viewer", "--mode", "fast"])))

    def test_a_finished_league_stops_the_server(self):
        from cec.build import engine_build_info
        from cec.web import app
        from cec.web.console import Console

        # A stand-in engine file: nothing is computed, but the server checks
        # that the league was made with this binary.
        engine = self.path("cec-engine")
        with open(engine, "wb") as handle:
            handle.write(b"not an engine\n")
        old = os.environ.get("CEC_ENGINE")
        os.environ["CEC_ENGINE"] = engine
        self.addCleanup(lambda: os.environ.pop("CEC_ENGINE", None) if old is None
                        else os.environ.__setitem__("CEC_ENGINE", old))
        db = self.path("done.sqlite")
        finished_league(db, build=engine_build_info(engine))
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        stream = io.StringIO()
        console = Console(stream=stream)
        box = {}

        def serve():
            box["code"] = app.main(["--quick", "--db", db, "--no-open", "--assume-viewer", "--mode", "fast",
                                    "--host", "127.0.0.1", "--port", str(port), "--exit-when-done"], console=console)

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        thread.join(60)
        console.close()
        self.assertFalse(thread.is_alive(), "the server did not stop by itself")
        self.assertEqual(box.get("code"), 0, stream.getvalue())
        self.assertIn("the league is finished; stopping (--exit-when-done)", stream.getvalue())
        # The single-instance claim is given back on the way out.
        from cec.broadcast import state as statemod
        from cec.store import Store

        with contextlib.closing(Store(db, readonly=True)) as store:
            self.assertIsNone(statemod.read_beat(store))


if __name__ == "__main__":
    unittest.main()
