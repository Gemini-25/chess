"""Unit tests: the broadcast clock (move pauses, thinking lines, phase
timing in the room, fast-mode order, mode changes)."""

import unittest

import common
import spectator as sp
from cec.broadcast import clock


def move(lines_nodes, nodes=None, book=0, stop="nodes", firsts=None):
    firsts = firsts or ["e2e4"] * len(lines_nodes)
    lines = [{"depth": i + 1, "score_cp": 0, "score_mate": None, "nodes": n, "pv": f"{firsts[i]} e7e5"}
             for i, n in enumerate(lines_nodes)]
    return {"book": book, "nodes": lines_nodes[-1] if nodes is None else nodes, "lines": lines,
            "extras": {"stop": stop}}


class PauseTest(unittest.TestCase):
    def setUp(self):
        self.settings = sp.screen_settings()

    def test_forced_moves_wait_the_minimum(self):
        self.assertEqual(clock.pause_ms(move([0], book=1), self.settings), 1000)
        self.assertEqual(clock.pause_ms(move([100, 200, 300], stop="budget"), self.settings), 1000)

    def test_pause_follows_shown_lines_and_changes(self):
        # One line only: no intermediate line, base 1.2 s.
        self.assertEqual(clock.pause_ms(move([500]), self.settings), 1200)
        # Three lines: two intermediate (2 x 0.15), no change.
        self.assertEqual(clock.pause_ms(move([100, 200, 300]), self.settings), 1500)
        # Two changes of the first move among the intermediate lines.
        m = move([100, 200, 300, 400], firsts=["e2e4", "d2d4", "e2e4", "c2c4"])
        self.assertEqual(clock.pause_ms(m, self.settings), 1200 + 2 * 400 + 3 * 150)

    def test_pause_is_clamped_to_one_to_three_seconds(self):
        many = move(list(range(100, 2100, 100)), firsts=["e2e4", "d2d4"] * 10)
        self.assertEqual(clock.pause_ms(many, self.settings), 3000)
        low = sp.screen_settings(move_pause_base_s=0.1)
        self.assertEqual(clock.pause_ms(move([500]), low), 1000)
        for n in range(1, 25):
            value = clock.pause_ms(move(list(range(10, 10 * n + 1, 10)), firsts=["a", "b", "c"] * 9), self.settings)
            self.assertTrue(1000 <= value <= 3000, value)

    def test_the_last_line_never_counts_nor_shows(self):
        # The last line decides the move: changing it changes nothing.
        a = move([100, 200, 300], firsts=["e2e4", "e2e4", "e2e4"])
        b = move([100, 200, 300], firsts=["e2e4", "e2e4", "g1f3"])
        self.assertEqual(clock.pause_ms(a, self.settings), clock.pause_ms(b, self.settings))
        self.assertEqual(len(clock.think_schedule(a, 1500)), 2)

    def test_comment_bonus(self):
        self.assertEqual(clock.pause_ms(move([500]), self.settings, comment_before=True), 1700)
        many = move(list(range(100, 2100, 100)), firsts=["e2e4", "d2d4"] * 10)
        self.assertEqual(clock.pause_ms(many, self.settings, comment_before=True), 3000)

    def test_think_schedule(self):
        m = move([100, 400, 1000])
        self.assertEqual(clock.think_schedule(m, 2000), [180, 720])
        self.assertEqual(clock.think_schedule(move([0], book=1), 1000), [])
        self.assertEqual(clock.think_schedule(move([0, 0], nodes=0), 1000), [])

    def test_pause_uses_the_move_only(self):
        # The pause of move t is a function of move t alone: the rest of the
        # game (its length, later moves) never enters.
        moves = sp.synthetic_moves(30)
        alone = [clock.pause_ms(m, self.settings) for m in moves[:10]]
        cut = [clock.pause_ms(m, self.settings) for m in sp.synthetic_moves(10)]
        self.assertEqual(alone, cut)


class RoomTimingTest(common.TempDirTestCase):
    def make(self, **kwargs):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("t.sqlite"), **kwargs)
        self.addCleanup(writer.close)
        return room, source, sched, hub, clk

    def test_phase_lengths_and_order_in_a_match(self):
        room, source, sched, hub, clk = self.make()
        room.command("start")
        room.step(clk.now)  # the gate asks for round 1, the fake computes it
        room.step(clk.now)
        self.assertEqual(room.round_phase(), "intro")
        sp.run_for(room, clk, 9.75)
        self.assertEqual(room.round_phase(), "intro")
        sp.run_for(room, clk, 0.5)
        self.assertEqual(room.round_phase(), "live")
        games = {g.slot.job_id: g for g in room.round.games()}
        firsts = [g for g in games.values() if g.slot.game_no == 1]
        seconds = [g for g in games.values() if g.slot.game_no == 2]
        # Every match starts its first game together; second games wait.
        self.assertEqual({g.position.phase for g in firsts}, {"pregame"})
        self.assertEqual({g.position.phase for g in seconds}, {"scheduled"})
        sp.run_for(room, clk, 5.5)
        self.assertEqual({g.position.phase for g in firsts}, {"pregame"})
        sp.run_for(room, clk, 0.75)
        self.assertEqual({g.position.phase for g in firsts}, {"live"})
        # Game 2 of a match never starts before game 1 is done.
        for _ in range(400):
            clk.advance(0.25)
            room.step(clk.now)
            for match, (g1, g2) in [(m, gs) for m, gs in room.round.matches]:
                if g2.position.phase != "scheduled":
                    self.assertEqual(g1.position.phase, "done")
        self.assertGreaterEqual(room.rounds_completed, 1)

    def test_moves_come_at_their_pauses(self):
        room, source, sched, hub, clk = self.make(speed=1.0)
        room.command("start")
        room.step(clk.now)
        game = room.round.matches[0][1][0] if room.round else None
        live_at = None
        moves = []
        for _ in range(2000):
            clk.advance(0.05)
            channel = None if room.round is None else f"live:{room.round.matches[0][1][0].slot.job_id}"
            before = len(hub.of_type("move", channel))
            room.step(clk.now)
            game = room.round.matches[0][1][0]
            if live_at is None and game.position.phase == "live":
                live_at = clk.now
            if len(hub.of_type("move", f"live:{game.slot.job_id}")) > before:
                moves.append(round(clk.now - live_at, 2))
            if len(moves) == 4:
                break
        # Book moves: 1.0 s each; then the pause of the move itself.
        self.assertAlmostEqual(moves[0], 1.0, delta=0.06)
        self.assertAlmostEqual(moves[1], 2.0, delta=0.06)
        third = clock.pause_ms(game.record["moves"][2], room.settings) / 1000
        self.assertAlmostEqual(moves[2], 2.0 + third, delta=0.06)

    def test_large_steps_reveal_everything_due_in_order(self):
        room, source, sched, hub, clk = self.make(speed=40.0)
        room.command("start")
        room.step(clk.now)
        for _ in range(12):
            clk.advance(1.0)
            room.step(clk.now)
        plies = {}
        for ch, msg in hub.messages:
            if msg["type"] == "move":
                gid = msg["gid"]
                self.assertEqual(msg["ply"], plies.get(gid, 0) + 1)
                plies[gid] = msg["ply"]
            if msg["type"] == "think":
                self.assertEqual(msg["ply"], plies.get(msg["gid"], 0) + 1)
        self.assertTrue(plies)

    def test_virtual_time_stops_without_viewers_and_when_paused(self):
        room, source, sched, hub, clk = self.make(viewers=0)
        room.command("start")
        sp.run_for(room, clk, 30)
        self.assertEqual(room.clock_state(), "no_viewers")
        self.assertEqual(room.round_phase(), "intro")
        self.assertEqual(room.round.timer, 0)
        hub.watching = 1
        sp.run_for(room, clk, 11)
        self.assertEqual(room.round_phase(), "live")
        room.command("pause")
        sp.run_for(room, clk, 60)
        self.assertEqual(room.clock_state(), "paused")
        self.assertTrue(all(g.position.phase in ("pregame", "scheduled") for g in room.round.games()))

    def test_assume_viewer(self):
        room, source, sched, hub, clk = self.make(viewers=0, assume_viewer=True)
        room.command("start")
        sp.run_for(room, clk, 11)
        self.assertEqual(room.clock_state(), "running")
        self.assertEqual(room.round_phase(), "live")

    def test_round_waits_until_all_its_games_are_computed(self):
        writer, source, _ = sp.make_league(self.path("w.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source, auto=False)
        room, _, _, _, hub, clk = sp.make_room(None, scheduler=sched, writer_source=(writer, source))
        room.command("start")
        sp.run_for(room, clk, 2)
        self.assertEqual(room.clock_state(), "waiting")
        sched.compute(sched.wanted[:5])
        sp.run_for(room, clk, 2)
        self.assertEqual(room.clock_state(), "waiting")
        self.assertEqual(room.compute_progress(), (5, 6))
        sched.compute()
        sp.run_for(room, clk, 0.5)
        self.assertEqual(room.round_phase(), "intro")
        self.assertEqual(room.clock_state(), "running")


class FastModeTest(common.TempDirTestCase):
    def test_fast_mode_keeps_round_and_game_order(self):
        writer, source, _ = sp.make_league(self.path("f.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source, auto=False)
        room, _, _, _, hub, clk = sp.make_room(None, scheduler=sched, writer_source=(writer, source),
                                               mode="fast", viewers=0)
        room.command("start")
        room.step(clk.now)
        wanted = list(sched.wanted)
        # Fast mode computes rounds in order, several ahead.
        self.assertTrue(any("/r02/" in j for j in wanted))
        # Game 2 of board 1 and a round-2 game finish first: both are held.
        sched.compute(["s1/r01/d1/b1/g2", "s1/r02/d1/b1/g1"])
        room.step(clk.now)
        self.assertEqual(room.round_index, 1)
        held = {g.slot.job_id: g.position.phase for g in room.round.games()}
        self.assertEqual(held["s1/r01/d1/b1/g2"], "scheduled")
        sched.compute(["s1/r01/d1/b1/g1"])
        room.step(clk.now)
        held = {g.slot.job_id: g.position.phase for g in room.round.games()}
        self.assertEqual(held["s1/r01/d1/b1/g1"], "done")
        self.assertEqual(held["s1/r01/d1/b1/g2"], "done")
        self.assertEqual(room.round_index, 1)
        sched.compute([j for j in sched.wanted if "/r01/" in j])
        room.step(clk.now)
        self.assertEqual(room.round_index, 2)
        order = [m["gid"] for ch, m in hub.messages if m["type"] == "phase" and m["phase"] == "done" and ch == "multi"]
        rounds = [int(gid.split("/")[1][1:]) for gid in order]
        self.assertEqual(rounds, sorted(rounds))
        for gid in order:
            if gid.endswith("g2"):
                self.assertLess(order.index(gid[:-1] + "1"), order.index(gid))

    def test_fast_mode_runs_to_the_end_without_viewers(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("e.sqlite"), mode="fast", viewers=0)
        self.addCleanup(writer.close)
        room.command("start")
        for _ in range(40):
            room.step(clk.advance(0.1))
        self.assertTrue(room.finished)
        self.assertEqual(room.clock_state(), "finished")
        self.assertEqual(room.rounds_completed, 10)

    def test_watch_to_fast_reveals_the_rest_of_the_round(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("m.sqlite"))
        self.addCleanup(writer.close)
        room.command("start")
        sp.run_for(room, clk, 20)
        self.assertEqual(room.round_index, 1)
        room.command("mode", "fast")
        room.step(clk.advance(0.1))
        self.assertGreaterEqual(room.round_index, 2)
        room.command("mode", "watch")
        room.step(clk.advance(0.1))
        self.assertEqual(room.mode, "watch")

    def test_skip_round(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("s.sqlite"))
        self.addCleanup(writer.close)
        room.command("start")
        sp.run_for(room, clk, 20)
        room.command("skip_round")
        room.step(clk.advance(0.1))
        self.assertEqual(room.round_phase(), "outro")
        self.assertTrue(all(g.position.phase == "done" for g in room.round.games()))
        sp.run_for(room, clk, 5.5)
        self.assertEqual(room.round_index, 2)
        self.assertEqual(room.round_phase(), "intro")


if __name__ == "__main__":
    unittest.main()
