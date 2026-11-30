"""The director (docs/m5-spectator.md 11, 16.2)."""

import types
import unittest

import common  # noqa: F401
from cec.broadcast import visibility as gate
from cec.broadcast.director import Director
from cec.source import RatingBook, Stakes

import spectator as sp


def game(gid, white, black, phase="scheduled", visible=0, refs=None, game_no=1, lines=()):
    refs = refs or [0] * 40
    record = {
        "start_ref_cp": 0,
        "moves": [{"ply": i + 1, "ref_cp": cp} for i, cp in enumerate(refs)],
        "cm_lines": list(lines),
    }
    slot = types.SimpleNamespace(job_id=gid, white=white, black=black, game_no=game_no)
    return types.SimpleNamespace(slot=slot, position=gate.Position(phase, visible), record=record)


def match(key, division, board, *games):
    m = types.SimpleNamespace(key=key, division=division, board=board, players=(games[0].slot.white,
                                                                                games[0].slot.black))
    return (m, list(games))


def rnd(index, phase, *matches):
    return types.SimpleNamespace(index=index, phase=phase, matches=list(matches))


def book(ratings):
    b = RatingBook(1500, 20, list(ratings), [])
    b.current.update(ratings)
    return b


PLAYERS = {k: {"key": k, "awakened": k.startswith("aw")} for k in ("a", "b", "c", "d", "e", "f", "aw1", "aw2")}


class DirectorTest(unittest.TestCase):
    def test_earlier_items_always_win(self):
        d = Director()
        # m1: stakes 1 but a 300 Elo gap; m2: no stakes but a 10 Elo gap.
        m1 = match("m1", 1, 2, game("g1", "a", "b"))
        m2 = match("m2", 1, 1, game("g2", "c", "d"))
        ratings = book({"a": 1700, "b": 1400, "c": 1500, "d": 1510})
        stakes = {"m1": Stakes(("a",), ("relegation",)), "m2": Stakes((), ())}
        gid, reason = d.choose(rnd(1, "intro", m1, m2), stakes, ratings, PLAYERS)
        self.assertEqual(gid, "g1")
        self.assertEqual(reason, "강등권 싸움")
        # equal stakes: the rating gap decides, and the reason says it
        d = Director()
        gid, reason = d.choose(rnd(1, "intro", m1, m2), {}, ratings, PLAYERS)
        self.assertEqual((gid, reason), ("g2", "레이팅 10점 차"))

    def test_swing_only_when_choosing_and_said_plainly(self):
        d = Director()
        calm = match("m1", 1, 1, game("g1", "a", "b"))
        wild = match("m2", 1, 2, game("g2", "c", "d", refs=[0, 20, -300, 10] + [0] * 30))
        ratings = book({})
        gid, reason = d.choose(rnd(1, "intro", calm, wild), {}, ratings, PLAYERS)
        # Picked for the swing, but the reason only names visible items
        # (verification F2: "볼만한 판" hinted at a coming swing).
        self.assertEqual((gid, reason), ("g2", "레이팅 0점 차"))
        far = book({"a": 1500, "b": 1500, "c": 1500, "d": 1900})
        d = Director()
        calm2 = match("m1", 1, 1, game("g1", "a", "b"))
        wild2 = match("m2", 1, 2, game("g2", "c", "d", refs=[0, 20, -300, 10] + [0] * 30))
        gid, reason = d.choose(rnd(1, "intro", calm2, wild2), {}, far, PLAYERS)
        self.assertEqual(gid, "g1")
        for score in ((0, 0, 2, 0), (0, 0, 1, 0)):
            self.assertEqual(d.reason_for(wild2[0], score, 400, {}, decided=2), "다음 판")
        # once on air, a swing elsewhere never moves the screen
        g2 = wild[1][0]
        g2.position = gate.Position("live", 5)
        calm[1][0].record["moves"][10]["ref_cp"] = 900
        calm[1][0].position = gate.Position("live", 5)
        self.assertIsNone(d.choose(rnd(1, "live", calm, wild), {}, ratings, PLAYERS, vt=600000))

    def test_a_game_in_its_last_moves_is_not_picked_after_a_game_ends(self):
        # Verification (UI 11): the director picked a game one move before
        # its end. Ending games are skipped while another one goes on.
        d = Director()
        followed = match("m1", 1, 1, game("g1", "a", "b"))
        ending = match("m2", 1, 2, game("g2", "c", "d", phase="live", visible=38, refs=[0] * 40))
        going = match("m3", 1, 3, game("g3", "e", "f", phase="live", visible=10, refs=[0] * 40))
        ratings = book({"a": 1500, "b": 1500, "c": 1500, "d": 1500, "e": 1500, "f": 1800})
        self.assertEqual(d.choose(rnd(1, "intro", followed, ending, going), {}, ratings, PLAYERS)[0], "g1")
        followed[1][0].position = gate.Position("done", 40)
        gid, _reason = d.choose(rnd(1, "live", followed, ending, going), {}, ratings, PLAYERS, vt=1000)
        self.assertEqual(gid, "g3")
        # only ending games left: one of them all the same
        d2 = Director()
        first = match("m1", 1, 1, game("g1", "a", "b"))
        d2.choose(rnd(1, "intro", first, ending), {}, ratings, PLAYERS)
        first[1][0].position = gate.Position("done", 40)
        self.assertEqual(d2.choose(rnd(1, "live", first, ending), {}, ratings, PLAYERS, vt=1000)[0], "g2")

    def test_awakened_pair_only_when_both(self):
        d = Director()
        one = match("m1", 1, 1, game("g1", "aw1", "a"))
        both = match("m2", 1, 2, game("g2", "aw1", "aw2"))
        gid, reason = d.choose(rnd(1, "intro", one, both), {}, book({}), PLAYERS)
        self.assertEqual((gid, reason), ("g2", "각성 선수끼리"))  # rating ties, then the pair decides
        self.assertEqual(d.score(both[0], both[1][0], {}, book({}), PLAYERS)[0][3], 1)
        self.assertEqual(d.score(one[0], one[1][0], {}, book({}), PLAYERS)[0][3], 0)

    def test_switch_mid_game_only_when_stakes_rose(self):
        d = Director({"min_dwell_s": 45})
        m1 = match("m1", 1, 1, game("g1", "a", "b"))
        m2 = match("m2", 1, 2, game("g2", "c", "d"))
        ratings = book({})
        self.assertEqual(d.choose(rnd(1, "intro", m1, m2), {}, ratings, PLAYERS, vt=0)[0], "g1")
        m1[1][0].position = gate.Position("live", 10)
        m2[1][0].position = gate.Position("live", 10)
        rose = {"m2": Stakes(("c",), ("champion",))}
        self.assertIsNone(d.choose(rnd(1, "live", m1, m2), rose, ratings, PLAYERS, vt=30000))  # too soon
        m1[1][0].record["cm_lines"] = [{"at_ply": 8, "after_end": False}]
        self.assertIsNone(d.choose(rnd(1, "live", m1, m2), rose, ratings, PLAYERS, vt=50000))  # a line just now
        m1[1][0].record["cm_lines"] = [{"at_ply": 2, "after_end": False}]
        self.assertIsNone(d.choose(rnd(1, "live", m1, m2), {}, ratings, PLAYERS, vt=50000))  # nothing rose
        self.assertEqual(d.choose(rnd(1, "live", m1, m2), rose, ratings, PLAYERS, vt=50000), ("g2", "우승 경쟁"))

    def test_after_a_game_the_match_goes_on_when_level(self):
        d = Director()
        g1 = game("m1/g1", "a", "b")
        g2 = game("m1/g2", "b", "a", game_no=2)
        other = game("m2/g1", "c", "d")
        m1 = match("m1", 1, 1, g1, g2)
        m2 = match("m2", 1, 2, other)
        ratings = book({})
        self.assertEqual(d.choose(rnd(1, "intro", m1, m2), {}, ratings, PLAYERS)[0], "m1/g1")
        g1.position = gate.Position("done", 40)
        g2.position = gate.Position("pregame")
        other.position = gate.Position("live", 30)
        self.assertEqual(d.choose(rnd(1, "live", m1, m2), {}, ratings, PLAYERS), ("m1/g2", "2국 이어서"))
        # a new round always chooses afresh
        m3 = match("m3", 1, 1, game("r2/g1", "a", "c"))
        self.assertEqual(d.choose(rnd(2, "intro", m3), {}, ratings, PLAYERS)[0], "r2/g1")


class RoomDirectorTest(common.TempDirTestCase):
    def test_a_whole_round_always_has_something_on_air(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("d.sqlite"), speed=4.0)
        self.addCleanup(writer.close)
        room.command("start")
        room.step(clk.now)
        samples = 0
        started = False
        while room.rounds_completed < 1:
            room.step(clk.advance(0.5))
            rnd = room.round
            if rnd is None:
                continue
            started = True
            samples += 1
            if rnd.phase in ("intro", "outro"):
                continue
            focus = room.focus["gid"]
            followed = next(g for g in rnd.games() if g.slot.job_id == focus)
            self.assertIn(followed.position.phase, ("scheduled", "pregame", "live", "postgame"),
                          (focus, followed.position))
            self.assertLess(samples, 5000)
        self.assertTrue(started)
        cards = [m for m in hub.of_type("phase") if m.get("card")]
        self.assertTrue(any(m["card"]["kind"] == "pregame" for m in cards))
        self.assertTrue(any(m["card"]["kind"] == "postgame" for m in cards))
        reasons = [why for _vt, _from, _to, why in room.director.switches]
        self.assertNotIn("stakes rose", reasons[:1])


if __name__ == "__main__":
    unittest.main()
