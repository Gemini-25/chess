"""The player screen (docs/m5-spectator.md 10.6): only games whose broadcast
is over count, and every statistic of the spec is there."""

import common
import spectator as sp
from cec.broadcast import playerstats
from cec.broadcast import state as statemod


class PlayerStatsTest(common.TempDirTestCase):
    def test_player_page_counts_broadcast_games_only(self):
        db = self.path("p.sqlite")
        writer, source, _ = sp.make_league(db)
        room, _w, _s, _sched, _hub, clk = sp.make_room(None, writer_source=(writer, source))
        self.addCleanup(writer.close)
        room.command("start")
        room.step(clk.now)
        while room.rounds_completed < 1:
            room.step(clk.advance(0.25))
        # into round 2, with games of round 2 on air and computed ahead
        for _ in range(200):
            room.step(clk.advance(0.25))
        writer.flush()
        snap = room.snapshot()
        done = list(snap["done"])
        done_ids = {d["gid"] for d in done}
        computed = set(room.results)
        self.assertTrue(computed - done_ids, "some games are computed but not over on air")
        players = {p["key"]: p for p in snap["players"]}
        seen = []

        def stats_of(gid, side):
            seen.append(gid)
            self.assertIn(gid, done_ids)
            record = statemod.read_record(db, source.run_id, gid)
            return playerstats.game_stats(record, side)

        for key in players:
            page = playerstats.summary(key, players, done, snap["ctx"].book, snap["standings"], stats_of)
            mine = [d for d in done if key in (d["white"], d["black"])]
            self.assertEqual(page["record"]["games"], len(mine))
            self.assertEqual(page["record"]["wins"] + page["record"]["draws"] + page["record"]["losses"], len(mine))
            self.assertEqual(set(page["style"]), set(playerstats.STAT_KEYS) | {"phase_budget"})
            for item in page["recent"]:
                self.assertIn(item["gid"], done_ids)
            if mine:
                self.assertEqual(page["style"]["plies"]["games"], len(mine))
            self.assertNotIn("profile", str(page["player"]))
        self.assertTrue(seen)
        self.assertIsNone(playerstats.summary("nobody", players, done, snap["ctx"].book, None, stats_of))
        room.stop()


if __name__ == "__main__":
    import unittest

    unittest.main()
