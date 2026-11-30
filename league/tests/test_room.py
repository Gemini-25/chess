"""Unit tests: the broadcast room with a fake computing side (gate,
persistence and resuming, control, failures)."""

import os
import sqlite3
import unittest

import common
import spectator as sp
from cec.broadcast import state as statemod


class GateTest(common.TempDirTestCase):
    def test_watch_mode_computes_rounds_r_and_r_plus_1_only(self):
        writer, source, _ = sp.make_league(self.path("g.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source)
        room, *_rest = sp.make_room(None, scheduler=sched, writer_source=(writer, source))
        clk = _rest[-1]
        room.step(clk.now)
        self.assertEqual({j.split("/")[1] for j in sched.wanted}, {"r01"})
        room.command("start")
        for _ in range(3000):
            room.step(clk.advance(0.5))
            current = room.round_index
            allowed = {f"r{r:02d}" for r in (current, current + 1)} if current else {"r01"}
            self.assertLessEqual({j.split("/")[1] for j in sched.wanted}, allowed)
            # Nothing beyond r + 1 is ever computed.
            self.assertTrue(all(int(j.split("/")[1][1:]) <= max(1, current) + 1 for j in sched.done))
            if room.rounds_completed >= 3:
                break
        self.assertGreaterEqual(room.rounds_completed, 3)

    def test_jobs_go_out_in_round_then_game_order(self):
        writer, source, _ = sp.make_league(self.path("o.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source, auto=False)
        room, *_rest = sp.make_room(None, scheduler=sched, writer_source=(writer, source))
        room.command("start")
        sched.compute()
        room.step(_rest[-1].now)
        room.step(_rest[-1].now)
        order = [tuple(int(x[1:]) for x in j.split("/")[1:]) for j in sched.wanted]
        keyed = [(r, g, d, b) for r, d, b, g in order]
        self.assertEqual(keyed, sorted(keyed))


class PersistenceTest(common.TempDirTestCase):
    def rows(self, db_path):
        db = sqlite3.connect(db_path)
        try:
            state = db.execute("SELECT round, phase, paused, started, mode FROM bc_state").fetchall()
            games = dict(
                (r[0], (r[1], r[2])) for r in db.execute("SELECT job_id, phase, visible_ply FROM bc_games")
            )
            return state, games
        finally:
            db.close()

    def test_restart_goes_on_where_it_stopped(self):
        db = self.path("p.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, sched, hub, clk = sp.make_room(None, writer_source=(writer, source))
        room.command("start")
        sp.run_for(room, clk, 25)
        live = [g for g in room.round.games() if g.position.phase == "live"]
        self.assertTrue(live)
        shown = {g.slot.job_id: g.position.visible_ply for g in room.round.games()}
        room.stop()
        writer.close()
        state, games = self.rows(db)
        self.assertEqual(state[0][:2], (1, "live"))
        for job_id, ply in shown.items():
            self.assertEqual(games[job_id][1], ply)

        # A new room on the same file: same positions, the live games go on
        # from the stored ply (the pause is measured again).
        writer2, source2, warnings = sp.make_league(db)
        self.addCleanup(writer2.close)
        self.assertEqual(warnings, [])
        self.assertEqual(source2.name, source.name)
        room2, _w, _s, sched2, hub2, clk2 = sp.make_room(None, writer_source=(writer2, source2))
        self.assertTrue(room2.started)
        self.assertEqual(room2.round_index, 1)
        self.assertEqual({g.slot.job_id: g.position.visible_ply for g in room2.round.games()}, shown)
        self.assertTrue(all(g.record is not None for g in room2.round.games()))
        # The stored games are known as computed: nothing is played again.
        self.assertTrue(set(sched.done) <= set(sched2.done))
        room2.step(clk2.now)
        first = {}
        for _ in range(40):
            start = len(hub2.messages)
            room2.step(clk2.advance(0.25))
            for _ch, msg in hub2.messages[start:]:
                if msg["type"] == "move":
                    first.setdefault(msg["gid"], msg["ply"])
        for gid, ply in first.items():
            self.assertEqual(ply, shown[gid] + 1)

    def test_earlier_rounds_still_answer_after_a_restart(self):
        # Verification F4: /api/round?index=k gave 404 for every round
        # broadcast before the restart.
        db = self.path("f4.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, _sched, _hub, clk = sp.make_room(None, writer_source=(writer, source))
        room.command("start")
        room.step(clk.now)
        while room.rounds_completed < 2:
            room.step(clk.advance(0.25))
        before = {k: v for k, v in room.snapshot()["rounds"].items() if k < room.round_index}
        room.stop()
        writer.close()
        writer2, source2, _ = sp.make_league(db)
        self.addCleanup(writer2.close)
        room2, *_rest = sp.make_room(None, writer_source=(writer2, source2))
        room2.step(_rest[-1].now)
        after = room2.snapshot()["rounds"]
        self.assertEqual(set(before), {1, 2})
        for index, message in before.items():
            again = after.get(index)
            self.assertIsNotNone(again, index)
            self.assertEqual([m["key"] for m in again["matches"]], [m["key"] for m in message["matches"]])
            self.assertEqual([[g["result"] for g in m["games"]] for m in again["matches"]],
                             [[g["result"] for g in m["games"]] for m in message["matches"]])

    def test_standings_follow_the_games_own_postgame_message(self):
        # Verification F5: the table came one sequence number before the
        # game's postgame phase message.
        writer, source, _ = sp.make_league(self.path("f5.sqlite"))
        self.addCleanup(writer.close)
        room, _w, _s, _sched, hub, clk = sp.make_room(None, writer_source=(writer, source))
        room.command("start")
        room.step(clk.now)
        while room.rounds_completed < 1:
            room.step(clk.advance(0.25))
        seen = 0
        for index, (ch, msg) in enumerate(hub.messages):
            if ch == "standings" and index > 0 and msg.get("counted"):
                previous = [m for c, m in hub.messages[:index] if m.get("type") == "phase" and m.get("phase") == "postgame"]
                self.assertTrue(previous)
                seen += 1
                # The nearest phase message before the table is a postgame one.
                before = [m for c, m in hub.messages[:index] if m.get("type") == "phase"]
                self.assertEqual(before[-1]["phase"], "postgame")
        self.assertGreater(seen, 0)

    def test_paused_and_mode_survive_a_restart(self):
        db = self.path("q.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, sched, hub, clk = sp.make_room(None, writer_source=(writer, source))
        room.command("start")
        sp.run_for(room, clk, 2)
        room.command("pause")
        room.command("mode", "fast")
        room.step(clk.advance(0.1))
        room.stop()
        writer.close()
        writer2, source2, _ = sp.make_league(db)
        self.addCleanup(writer2.close)
        room2, *_ = sp.make_room(None, writer_source=(writer2, source2))
        self.assertTrue(room2.paused)
        self.assertEqual(room2.mode, "fast")

    def test_positions_are_written_after_their_messages(self):
        # The writer queue is worked in order and the room hands its
        # position to the writer only after publishing; check the order
        # of calls with a recording writer.
        db = self.path("r.sqlite")
        writer, source, _ = sp.make_league(db)
        self.addCleanup(writer.close)
        events = []
        hub = sp.FakeHub()
        original_publish = hub.publish
        hub.publish = lambda messages, snapshot: (events.append(("publish", len(messages))),
                                                   original_publish(messages, snapshot))
        original_submit = writer.submit
        writer.submit = lambda fn: (events.append(("submit", getattr(fn, "__name__", ""))), original_submit(fn))
        room, *_rest = sp.make_room(None, hub=hub, writer_source=(writer, source))
        clk = _rest[-1]
        original_step = room.step
        room.step = lambda now=None: (events.append(("step", "")), original_step(now))
        room.command("start")
        sp.run_for(room, clk, 20)
        writer.submit = original_submit
        steps = []
        for kind, name in events:
            if kind == "step":
                steps.append([])
            elif steps:
                steps[-1].append(kind)
        checked = 0
        for step in steps:
            if "publish" in step and "submit" in step:
                # The position is handed to the writer after the messages.
                self.assertLess(step.index("publish"), len(step) - 1 - step[::-1].index("submit"))
                self.assertEqual(step[-1], "submit")
                checked += 1
        self.assertGreater(checked, 5)

    def test_finished_is_stored(self):
        db = self.path("f.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, sched, hub, clk = sp.make_room(None, writer_source=(writer, source), mode="fast")
        room.command("start")
        for _ in range(40):
            room.step(clk.advance(0.1))
        self.assertTrue(room.finished)
        room.stop()
        writer.close()
        writer2, source2, _ = sp.make_league(db)
        self.addCleanup(writer2.close)
        room2, *_ = sp.make_room(None, writer_source=(writer2, source2))
        self.assertTrue(room2.finished)
        self.assertEqual(room2.clock_state(), "finished")


class SafetyTest(common.TempDirTestCase):
    def test_profile_hash_mismatch_stops_computing(self):
        writer, source, _ = sp.make_league(self.path("h.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source)
        real = sp.synthetic_result

        def wrong(src, job, plies=12, result="1-0", termination="adjudication_resign", events=()):
            out = real(src, job, plies, result, termination, events)
            out["white_hash"] = "0" * 64
            return out

        sp.synthetic_result = wrong
        try:
            room, *_rest = sp.make_room(None, scheduler=sched, writer_source=(writer, source))
            room.step(_rest[-1].now)
            room.step(_rest[-1].now)
        finally:
            sp.synthetic_result = real
        self.assertIsNotNone(sched.stop_reason)
        self.assertEqual(room.results, {})
        errors = room.error_counts()
        self.assertEqual(errors["stop_kind"], "profile_hash")
        self.assertIn("--new", errors["stop_text"])
        self.assertFalse(errors["retryable"])

    def test_single_instance_beat(self):
        db = self.path("i.sqlite")
        writer, source, _ = sp.make_league(db)
        writer.run(lambda store: statemod.write_beat(store, 123, 8765, "abc"))
        writer.flush()
        beat = statemod.running_instance(db)
        self.assertEqual((beat["pid"], beat["port"], beat["nonce"]), (123, 8765, "abc"))
        self.assertIsNone(statemod.running_instance(db, now=beat["beat"] + 6))
        writer.run(lambda store: statemod.clear_beat(store, "other"))
        self.assertIsNotNone(statemod.running_instance(db))
        writer.run(lambda store: statemod.clear_beat(store, "abc"))
        self.assertIsNone(statemod.running_instance(db))
        writer.close()

    def test_claim_is_atomic_and_takes_over_dead_servers(self):
        # Verification: two starts within a second both passed the beat
        # check; a restart within 5 s of a crash was refused.
        import threading

        from cec.store import Store

        db = self.path("claim.sqlite")
        writer, _source, _ = sp.make_league(db)
        writer.close()
        alive = lambda pid: True  # noqa: E731
        count = 6
        results = ["not run"] * count
        barrier = threading.Barrier(count)

        def claim(i):
            store = Store(db)  # one connection per thread, like one per process
            try:
                barrier.wait()
                results[i] = statemod.claim_instance(store, 1000 + i, f"n{i}", alive=alive)
            finally:
                store.close()

        threads = [threading.Thread(target=claim, args=(i,)) for i in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        winners = [i for i, r in enumerate(results) if r is None]
        self.assertEqual(len(winners), 1, results)
        for r in results:
            if r is not None:
                self.assertEqual(r["nonce"], f"n{winners[0]}")
        store = Store(db)
        self.addCleanup(store.close)
        self.assertIsNotNone(statemod.claim_instance(store, 2000, "fresh", alive=alive))
        # The holder was killed (its process is gone): taken over at once.
        self.assertIsNone(statemod.claim_instance(store, 2000, "fresh", alive=lambda pid: False))
        # A beat older than 5 s is taken over even if the pid runs.
        beat = statemod.read_beat(store)
        self.assertEqual(beat["nonce"], "fresh")
        self.assertIsNone(statemod.claim_instance(store, 2001, "later", alive=alive, now=beat["beat"] + 6))
        self.assertTrue(statemod.pid_alive(os.getpid()))



class CommentaryRoomTest(common.TempDirTestCase):
    """Commentary made in the room: stored for every computed game, shown
    when known, kept across a restart (docs/m5-spectator.md 12.2, 12.5)."""

    def test_lines_are_stored_and_revealed_when_known(self):
        db = self.path("c.sqlite")
        room, writer, source, sched, hub, clk = sp.make_room(db, speed=6.0)
        room.command("start")
        room.step(clk.now)
        while room.rounds_completed < 1:
            start = len(hub.messages)
            room.step(clk.advance(0.25))
            games = {g.slot.job_id: g for g in room.round.games()} if room.round else {}
            for channel, msg in hub.messages[start:]:
                if msg["type"] != "comment":
                    continue
                game = games[msg["gid"]]
                line = next(l for l in game.record["cm_lines"] if l["text"] == msg["text"])
                if line["after_end"]:
                    self.assertIn(game.position.phase, ("postgame", "done"))
                else:
                    self.assertLessEqual(line["at_ply"], game.position.visible_ply if
                                         game.position.phase != "pregame" else 0)
                self.assertEqual(set(msg), {"type", "gid", "kind", "ply", "side", "text", "level"})
        writer.flush()
        db_rows = sqlite3.connect(db)
        try:
            computed = db_rows.execute("SELECT COUNT(*) FROM games").fetchone()[0]
            commented = db_rows.execute("SELECT COUNT(DISTINCT game_id) FROM commentary").fetchone()[0]
            kinds = {r[0] for r in db_rows.execute("SELECT kind FROM commentary")}
        finally:
            db_rows.close()
        # Every computed game has its lines, broadcast or not (round 2 too).
        self.assertGreater(computed, 6)
        self.assertEqual(commented, computed)
        self.assertTrue({"game_start", "book_end", "result"} <= kinds)
        self.assertEqual(room.skipped_lines, 0)
        texts = {g.slot.job_id: [l["text"] for l in g.record["cm_lines"]] for g in room.round.games()}
        writer.close()
        # A restart reads the same lines back.
        writer2, source2, _ = sp.make_league(db)
        self.addCleanup(writer2.close)
        room2, *_ = sp.make_room(None, writer_source=(writer2, source2))
        again = {g.slot.job_id: [l["text"] for l in (g.record or {}).get("cm_lines", [])] for g in room2.round.games()}
        self.assertEqual(again, texts)

    def test_replay_list_and_pauses(self):
        room, writer, source, sched, hub, clk = sp.make_room(self.path("r.sqlite"), speed=8.0)
        self.addCleanup(writer.close)
        room.command("start")
        room.step(clk.now)
        while room.rounds_completed < 1:
            room.step(clk.advance(0.25))
        done = room.snapshot()["done"]
        self.assertEqual(len(done), 6)
        self.assertTrue(all(d["kinds"] for d in done))
        from cec.broadcast import views
        writer.flush()
        gid = done[0]["gid"]
        view = views.archived_game(self.path("r.sqlite"), source.run_id, gid, room.slots[gid], room._ctx(), 1)
        self.assertEqual(view["phase"], "done")
        self.assertEqual(len(view["pauses"]), len(view["moves"]))
        self.assertTrue(all(1000 <= p <= 3000 for p in view["pauses"]))
        self.assertTrue(view["comments"])
        self.assertTrue(all(m["pv_short"] for m in view["moves"]))


class ModeSwitchTest(common.TempDirTestCase):
    def test_fast_then_watch_in_the_middle_of_a_round_goes_on(self):
        # Verification F1: a round entered in the fast mode has its games
        # `scheduled`; back in the watch mode they must still go on air.
        writer, source, _ = sp.make_league(self.path("f.sqlite"))
        self.addCleanup(writer.close)
        sched = sp.FakeScheduler(source, auto=False)
        room, *_rest = sp.make_room(None, scheduler=sched, writer_source=(writer, source))
        clk = _rest[-1]
        room.command("start")
        room.step(clk.now)
        sched.compute()
        sp.run_for(room, clk, 2)
        room.command("mode", "fast")
        for _ in range(10):
            room.step(clk.advance(0.5))
            sched.compute([j for j in sched.wanted if j.startswith("s1/r02/") and j.endswith("b1/g1")])
        self.assertEqual(room.round_index, 2)
        self.assertIn("scheduled", {g.position.phase for g in room.round.games()})
        room.command("mode", "watch")
        sched.compute()
        sp.run_for(room, clk, 600)
        self.assertGreater(room.round_index, 2)
        self.assertGreaterEqual(room.rounds_completed, 2)


class FastNoticeTest(common.TempDirTestCase):
    def test_fast_mode_notices_highlights_and_zones_only(self):
        # Verification F6: no zone notices, and round starts were noticed.
        writer, source, _ = sp.make_league(self.path("n.sqlite"))
        self.addCleanup(writer.close)
        winner = sorted(source._players)[-1]

        def results(job):
            # One player wins every game, the others draw: the title moves.
            white = next(k for k, row in source._players.items() if row["profile"] is job["white"]["profile"])
            black = next(k for k, row in source._players.items() if row["profile"] is job["black"]["profile"])
            return "1-0" if white == winner else "0-1" if black == winner else "1/2-1/2"

        sched = sp.FakeScheduler(source, results=results)
        room, _w, _s, _sched, hub, clk = sp.make_room(None, scheduler=sched, writer_source=(writer, source),
                                                       mode="fast")
        room.command("start")
        for _ in range(400):
            room.step(clk.advance(0.5))
            if room.finished:
                break
        self.assertTrue(room.finished)
        kinds = [m["kind"] for ch, m in hub.messages if ch == "notices"]
        self.assertNotIn("round_start", kinds)
        self.assertIn("round_end", kinds)
        self.assertIn("zone", kinds)
        texts = [m["text"] for ch, m in hub.messages if ch == "notices" and m["kind"] == "zone"]
        self.assertTrue(all("구역" in t or "우승" in t for t in texts), texts)


class RoomFailureTest(common.TempDirTestCase):
    def test_a_failing_publish_never_saves_a_position_ahead_of_the_screens(self):
        from cec.broadcast import views

        db = self.path("c.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, _sched, hub, clk = sp.make_room(None, writer_source=(writer, source))
        room.command("start")
        sp.run_for(room, clk, 30)
        original = views.game_view

        def broken(game, ctx):
            raise RuntimeError("injected")

        views.game_view = broken
        try:
            failures = 0
            for _ in range(200):
                try:
                    room.step(clk.advance(0.25))
                except RuntimeError:
                    failures += 1
        finally:
            views.game_view = original
        self.assertGreater(failures, 100)
        room.stop()
        writer.close()
        published = {}
        for _ch, msg in hub.messages:
            if msg.get("type") == "move":
                published[msg["gid"]] = max(published.get(msg["gid"], 0), msg["ply"])
        db_rows = sqlite3.connect(db)
        try:
            saved = {r[0]: (r[1], r[2]) for r in db_rows.execute("SELECT job_id, phase, visible_ply FROM bc_games")}
        finally:
            db_rows.close()
        self.assertTrue(published)
        for job_id, (phase, ply) in saved.items():
            self.assertLessEqual(ply, published.get(job_id, 0), job_id)
            self.assertNotIn(phase, ("postgame", "done"), job_id)
        # While publishing failed the clock stood still: at most the one
        # step that failed first got ahead of the screens.
        moved = max(g.position.visible_ply - published.get(g.slot.job_id, 0) for g in room.round.games())
        self.assertLessEqual(moved, 1)

    def test_the_room_thread_survives_errors_outside_step(self):
        import time

        writer, source, _ = sp.make_league(self.path("t.sqlite"))
        self.addCleanup(writer.close)
        room, *_rest = sp.make_room(None, writer_source=(writer, source))
        room.monotonic = time.monotonic
        room.wall = time.time
        calls = {"n": 0}
        original = room.next_wake_s

        def flaky():
            calls["n"] += 1
            if calls["n"] <= 3:
                raise ValueError("injected")
            return min(0.05, original())

        room.next_wake_s = flaky
        room.start_thread()
        try:
            deadline = time.time() + 5
            while calls["n"] < 6 and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(room._thread.is_alive())
            self.assertGreaterEqual(calls["n"], 6)
            # One terminal report per kind of error, one warning on screen.
            self.assertLessEqual(sum(1 for w in room.warnings if "방송실" in w), 1)
        finally:
            room.stop(timeout=3)


if __name__ == "__main__":
    unittest.main()
