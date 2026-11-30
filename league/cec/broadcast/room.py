"""The broadcast room: one thread that runs the computing gate, the
broadcast clock and the messages (docs/m5-spectator.md 4.1, 6).

Every wake-up (`step`):

    1. control commands (start, pause, resume, skip_round, skip_competition,
       mode, retry)
    2. finished computations: kept in memory, saved through the writer
    3. rounds: the next round starts once all its games are computed
    4. the computing gate: in the watch mode only rounds r and r + 1 are
       computed, in the fast mode the rounds in order
    5. virtual time (watch mode, clock running): everything that became due
       is revealed in order (thinking lines, moves, phases); the fast mode
       reveals computed games at once, in round and game order
    6. the director picks the game the live screen follows
    7. messages and the new snapshot go to the hub (one lock)
    8. the broadcast position goes to the writer, after the messages

The room reveals from memory; the database is read only when resuming.
Tests drive `step(now)` directly with a fake clock, source and scheduler.
"""

import collections
import queue
import threading
import time

from .. import commentary
from ..source import GameResult, NoMoreRounds, NotReady
from . import clock as clockmod
from . import machine
from . import state as statemod
from . import views
from . import visibility as gate
from .director import Director

SAVE_INTERVAL_S = 1.0
NOTICES_KEPT = 20
ZONE_KO = {"champion": "우승 자리", "promotion": "승격 구역", "relegation": "강등 구역"}
STOP_TEXT = {
    "pool_broken": "작업 프로세스가 10분 안에 세 번 멈춰 계산을 멈췄습니다. '다시 시도'를 누르세요. "
                   "또 멈추면 서버를 끄고 다시 켜세요",
    "build_changed": "계산하는 동안 엔진 파일이 바뀌어 계산을 멈췄습니다. 서버를 끄고 --new로 새 리그를 시작하세요",
    "profile_hash": "계산한 판의 프로필 해시가 리그 명단과 달라 계산을 멈췄습니다. 서버를 끄고 --new로 새 리그를 시작하세요",
    None: "계산이 멈췄습니다. 터미널을 보세요",
}
ROOM_ERROR_TEXT = "방송실에서 오류가 나서 방송을 멈췄습니다. 터미널을 보세요"


class _Game:
    __slots__ = ("slot", "round_index", "match", "position", "timer", "record", "done_seq", "budgets", "_pause")

    def __init__(self, slot, round_index, match, budgets):
        self.slot = slot
        self.round_index = round_index
        self.match = match
        self.position = gate.Position()
        self.timer = 0.0
        self.record = None
        self.done_seq = None
        self.budgets = budgets
        self._pause = None

    @property
    def plies(self):
        return len(self.record["moves"]) if self.record is not None else 0


class _Round:
    def __init__(self, round_obj, games_by_match):
        self.index = round_obj.index
        self.round = round_obj
        self.phase = "none"
        self.timer = 0.0
        self.outro_ms = None
        self.matches = games_by_match

    def games(self):
        return [game for _match, games in self.matches for game in games]


class Room:
    def __init__(
        self,
        source,
        scheduler,
        writer,
        hub,
        settings,
        mode="watch",
        speed=1.0,
        assume_viewer=False,
        jobs=1,
        log=None,
        monotonic=time.monotonic,
        wall=time.time,
        warnings=(),
    ):
        if mode not in machine.MODES:
            raise ValueError(f"unknown mode {mode!r}")
        self.source = source
        self.scheduler = scheduler
        self.writer = writer
        self.hub = hub
        self.settings = settings
        self.lengths = clockmod.PhaseLengths(settings)
        self.mode = mode
        self.speed = float(speed)
        self.assume_viewer = assume_viewer
        self.jobs = jobs
        self.log = log or (lambda text: None)
        self.monotonic = monotonic
        self.wall = wall
        self.warnings = list(warnings)
        info = source.describe()
        self.info = info
        self.source_label = info.label or info.name
        self.round_count = sum(c.rounds for c in info.competitions)
        self.players_public = {p.key: gate.public_player(p) for p in source.players(info.season)}

        self.started = False
        self.paused = False
        self.finished = False
        self.round = None
        self.round_index = 0
        self.upcoming = {}
        self.waiting_next = False
        self.skip_round = None
        self.fast_until = None
        self.rounds_completed = 0

        self.results = {}
        self.records = {}
        self.positions = {}
        self.round_of = {}
        self.slots = {}
        self.done_counter = 0
        self.notices = collections.deque(maxlen=NOTICES_KEPT)
        self.director = Director(settings.get("director") if hasattr(settings, "get") else None)
        self.focus = None
        self.viewer_count = 0
        self.templates = commentary.default_templates()
        self.skipped_lines = 0
        self.vt_ms = 0.0
        self._stakes = {}
        self._multi_dirty = False
        self._shown = []
        self._done_info = {}
        self._kinds = {}

        self._commands = queue.Queue()
        self._cond = threading.Condition()
        self._woken = False
        self._stop = False
        self._thread = None
        self._last_now = None
        self._out = []
        self._changed = set()
        self._dirty_games = set()
        self._dirty_state = True
        self._phase_changed = False
        self._last_save = None
        self._consumed = 0.0
        self._budget = 0.0
        self._step_wall = 0.0
        self._shown_version = 0
        self._book = None
        self._standings = None
        self._last_state = None
        self._last_control = None
        self._round_msgs = {}
        self._snapshot = None
        # Games of rounds that stopped being current before their rows
        # were written (the fast mode can finish several rounds in a step).
        self._recent_games = {}
        # The broadcast position as of the last publish that reached the
        # hub: only this is ever saved (6.7), so a failing step can never
        # store a position ahead of what the screens got.
        self._pub_state = None
        self._pub_rows = {}
        self._failing = False
        self._round_dirty = False
        self._zones_seen = None
        self._failed_reported = 0
        self.step_errors = 0
        self._errors_logged = set()

    # -- resuming ------------------------------------------------------------------

    def restore(self):
        """Reads the broadcast position and the stored games (once, at start)."""
        key = self.source.key
        run_id = self.source.run_id
        state, rows = self.writer.run(lambda store: statemod.load_position(store, key))
        stored = self.writer.run(lambda store: statemod.stored_results(store, run_id))
        self.scheduler.mark_done(stored)
        for index in range(1, self.round_count + 1):
            rnd = self.source.round(index, [])
            if isinstance(rnd, (NoMoreRounds, NotReady)):
                break
            for game in rnd.games():
                self.slots[game.job_id] = game
                self.round_of[game.job_id] = index
        for job_id, row in stored.items():
            slot = self.slots.get(job_id)
            if slot is not None:
                self.results[job_id] = self._game_result(slot, row)
        for job_id, row in rows.items():
            self.positions[job_id] = gate.Position(row["phase"], row["visible_ply"], 0)
            if row.get("done_seq") is not None:
                self.done_counter = max(self.done_counter, int(row["done_seq"]))
        if state is not None:
            self.mode = state["mode"] if state["mode"] in machine.MODES else self.mode
            self.paused = bool(state["paused"])
            self.started = bool(state["started"])
            index = int(state["round"])
            if state["phase"] == "finished":
                self.finished = True
                self.round_index = index
                if index:
                    self.round = self._make_round(index)
                    self.round.phase = "finished"
            elif index > 0:
                rnd = self._make_round(index)
                rnd.phase = state["phase"] if state["phase"] in ("intro", "live", "outro") else "intro"
                rnd.timer = 0.0
                self.round = rnd
                self.round_index = index
                for game in rnd.games():
                    row = rows.get(game.slot.job_id)
                    if row is not None:
                        game.position = gate.Position(row["phase"], row["visible_ply"], 0)
                        game.done_seq = row.get("done_seq")
                    game.timer = 0.0
                    self.positions[game.slot.job_id] = game.position
                self._load_records(rnd)
                if rnd.phase == "outro":
                    rnd.outro_ms = self.lengths.round_outro
            elif self.started:
                self.waiting_next = True
        self._kinds = self.writer.run(lambda store: statemod.comment_kinds(store, run_id))
        for job_id, position in self.positions.items():
            if position.phase == "done" and job_id in self.results:
                self._note_done(job_id)
        self._annotate()
        self._shown_changed()
        self._zone_notices()  # the baseline of the zone notices
        if self.round is not None:
            self._round_msgs[self.round.index] = views.round_message(self.round, self._ctx())
        for index in range(1, self.round_index):
            self._round_msgs[index] = self._past_round_message(index, rows)
        self._dirty_state = True

    def _past_round_message(self, index, rows):
        """The `round` message of a round broadcast before the restart, as
        it was answered then (its games are all over)."""
        rnd = self._make_round(index)
        if isinstance(rnd, (NoMoreRounds, NotReady)):
            return None
        for game in rnd.games():
            row = rows.get(game.slot.job_id)
            if row is not None:
                game.position = gate.Position(row["phase"], row["visible_ply"], 0)
        rnd.phase = "outro"
        message = views.round_message(rnd, self._ctx(), stakes={})
        # The records are not read back for old rounds: the shown results
        # come from the stored results (boards without a position).
        for match in message["matches"]:
            for entry in match["games"]:
                result = self.results.get(entry["gid"])
                position = self.positions.get(entry["gid"])
                if result is not None and position is not None and position.result_visible:
                    entry["result"] = result.result
        return message

    def _game_result(self, slot, row):
        return GameResult(
            job_id=slot.job_id,
            number=slot.number,
            round=self.round_of.get(slot.job_id, 0),
            match=slot.job_id.rsplit("/", 1)[0],
            white=slot.white,
            black=slot.black,
            result=row["result"],
            termination=row["termination"],
            plies=row["plies"],
        )

    def _load_records(self, rnd):
        missing = [g.slot.job_id for g in rnd.games() if g.record is None and g.slot.job_id in self.results]
        if missing:
            run_id = self.source.run_id
            records = self.writer.run(lambda store: statemod.load_records(store, run_id, missing))
            self.records.update(records)
        for game in rnd.games():
            if game.record is None:
                game.record = self.records.get(game.slot.job_id)

    # -- rounds ----------------------------------------------------------------------

    def _make_round(self, index):
        rnd = self.source.round(index, list(self.results.values()))
        if isinstance(rnd, (NoMoreRounds, NotReady)):
            return rnd
        matches = []
        for match in rnd.matches():
            games = []
            for slot in match.games:
                self.slots[slot.job_id] = slot
                self.round_of[slot.job_id] = index
                game = _Game(slot, index, match, self.source.job_budgets(slot.job))
                game.record = self.records.get(slot.job_id)
                games.append(game)
            matches.append((match, games))
        return _Round(rnd, matches)

    def _peek_round(self, index):
        """A round that is not shown yet (for the computing gate)."""
        if index < 1:
            return None
        if index not in self.upcoming:
            rnd = self._make_round(index)
            if isinstance(rnd, NotReady):
                return None
            self.upcoming[index] = rnd
        rnd = self.upcoming[index]
        return None if isinstance(rnd, NoMoreRounds) else rnd

    def _computed(self, rnd):
        return all(self.scheduler.is_done(g.slot.job_id) for g in rnd.games())

    def _start_round(self, index, with_intro=True):
        """Makes round `index` the current round (its intro starts)."""
        rnd = self._peek_round(index)
        if rnd is None:
            nxt = self.upcoming.get(index)
            if isinstance(nxt, NoMoreRounds) or index > self.round_count:
                self._finish()
            return False
        if self.fast_until is not None and rnd.round.competition != self.fast_until:
            self.fast_until = None
            self.mode = "watch"
        self.upcoming.pop(index, None)
        old = self.round
        old_phase = old.phase if old is not None else "none"
        if old is not None:
            for game in old.games():
                self._recent_games[game.slot.job_id] = game
        new_phase = "intro" if with_intro else "live"
        machine.check_round(old_phase, new_phase)
        rnd.phase = new_phase
        rnd.timer = 0.0
        for game in rnd.games():
            game.record = self.records.get(game.slot.job_id) or game.record
            self.positions[game.slot.job_id] = game.position
            self._dirty_games.add(game.slot.job_id)
        self.round = rnd
        self.round_index = index
        self.waiting_next = False
        self._load_records(rnd)
        self._trim_records()
        self._annotate()
        self._update_stakes()
        self._phase_changed = True
        self._dirty_state = True
        msg = views.round_message(rnd, self._ctx())
        self._round_msgs[index] = msg
        self._emit("round", msg)
        self._multi_dirty = True
        if self.mode == "watch":
            # The fast mode notices highlights only (6.8).
            self._notice("round_start", f"{rnd.round.label} 시작")
        self.log(f"round {rnd.index} started")
        if not with_intro:
            self._enter_live(rnd)
        return True

    def _enter_live(self, rnd):
        """Round intro over: game 1 of every match goes to its pregame."""
        if rnd.phase != "live":
            machine.check_round(rnd.phase, "live")
            rnd.phase = "live"
        rnd.timer = 0.0
        self._phase_changed = True
        self._dirty_state = True
        if self.mode == "watch" and self.skip_round != rnd.index:
            for _match, games in rnd.matches:
                first = games[0]
                if first.position.phase == "scheduled":
                    self._set_phase(first, "pregame")

    def _round_done(self, rnd):
        return all(g.position.phase == "done" for g in rnd.games())

    def _enter_outro(self, rnd, length):
        machine.check_round(rnd.phase, "outro")
        rnd.phase = "outro"
        rnd.timer = 0.0
        rnd.outro_ms = length
        self._phase_changed = True
        self._dirty_state = True
        self._notice("round_end", f"{rnd.round.label} 끝")
        self.log(f"round {rnd.index} finished")

    def _zone_notices(self):
        """At a round's end: players who came into or left a zone (title,
        promotion, relegation) since the last round's end. Notices in the
        fast mode only (6.8); the watch mode keeps the baseline."""
        rows = {}
        for division in (getattr(self, "_standings_msg", None) or {}).get("divisions", []):
            for row in division["rows"]:
                rows[row["key"]] = row.get("zone")
        before, self._zones_seen = self._zones_seen, rows
        if before is None or self.mode != "fast" or not self._shown:
            return
        for key, zone in rows.items():
            old = before.get(key)
            if zone == old:
                continue
            name = (self.players_public.get(key) or {}).get("name") or key
            if zone in ZONE_KO:
                self._notice("zone", f"{name}, {ZONE_KO[zone]}에 들었습니다")
            elif old in ZONE_KO:
                self._notice("zone", f"{name}, {ZONE_KO[old]}에서 나왔습니다")

    def _after_round(self, rnd):
        """The round is completely over: the next round, waiting or the end."""
        self.rounds_completed += 1
        self._zone_notices()
        if self.skip_round == rnd.index:
            self.skip_round = None
        self._round_msgs[rnd.index] = views.round_message(rnd, self._ctx())
        index = rnd.index + 1
        nxt = self._peek_round(index)
        if nxt is None:
            if isinstance(self.upcoming.get(index), NoMoreRounds) or index > self.round_count:
                self._finish()
            else:
                self.waiting_next = True
            return
        if self.mode == "fast":
            self._start_round(index, with_intro=False)
        elif self._computed(nxt):
            self._start_round(index, with_intro=True)
        else:
            self.waiting_next = True
            self._dirty_state = True

    def _finish(self):
        if self.finished:
            return
        if self.round is not None:
            machine.check_round(self.round.phase, "finished")
            self.round.phase = "finished"
        self.finished = True
        self.waiting_next = False
        self._phase_changed = True
        self._dirty_state = True
        self._notice("finished", "모든 라운드가 끝났습니다")
        self.log("the league is finished")

    def round_phase(self):
        if self.finished:
            return "finished"
        if self.round is None:
            return "none"
        return self.round.phase

    # -- games ------------------------------------------------------------------------

    def _set_phase(self, game, phase):
        machine.check_game(game.position.phase, phase)
        result_before = game.position.result_visible
        game.position.phase = phase
        game.timer = 0.0
        game.position.think_shown = 0
        if phase == "done" and game.done_seq is None:
            self.done_counter += 1
            game.done_seq = self.done_counter
        self._dirty_games.add(game.slot.job_id)
        self._changed.add(game.slot.job_id)
        self._phase_changed = True
        shown = phase in gate.RESULT_PHASES and not result_before
        if shown:
            self._shown_changed(emit=False)
        ctx = self._ctx()
        msg = views.phase_message(game, ctx)
        self._emit(f"live:{game.slot.job_id}", msg)
        self._emit("multi", msg)
        if shown:
            # The table after the game's own post-game message (F5).
            self._emit("standings", self._standings_msg)
        if phase == "pregame":
            self._emit_comments(game, gate.comments_at(game.record, 0))
        elif phase == "postgame":
            self._emit_comments(game, gate.comments_at(game.record, 0, after_end=True))
        if phase == "done":
            self._note_done(game.slot.job_id, game.record)
        if self.round is not None and game.round_index == self.round.index:
            # The round's game list follows every phase (pre-game, on air,
            # post-game, over): one `round` message at the end of the step.
            self._round_dirty = True

    def _pause_for(self, game):
        ply = game.position.visible_ply + 1
        if game._pause is None or game._pause[0] != ply:
            move = game.record["moves"][ply - 1]
            # Reading time when a line appeared with the move before (6.3).
            commented = ply > 1 and bool(gate.comments_at(game.record, ply - 1))
            pause = clockmod.pause_ms(move, self.settings, comment_before=commented)
            game._pause = (ply, pause, clockmod.think_schedule(move, pause))
        return game._pause[1], game._pause[2]

    def _reveal_move(self, game):
        ply = game.position.visible_ply + 1
        game.position.visible_ply = ply
        game.position.think_shown = 0
        self._dirty_games.add(game.slot.job_id)
        self._changed.add(game.slot.job_id)
        t = self.wall() * 1000.0
        due = self._step_wall - (self._budget - self._consumed) / max(self.speed, 1e-9)
        self._emit(f"live:{game.slot.job_id}", views.move_message(game, ply, round(min(due, t)), round(t)))
        lines = gate.comments_at(game.record, ply)
        self._emit("multi", views.board_message(game, ply, lines[-1]["kind"] if lines else None))
        self._emit_comments(game, lines)

    def _reveal_all(self, game):
        """Fast mode and skipped rounds: the whole game at once."""
        if game.position.phase == "done":
            return
        game.position.visible_ply = game.plies
        game.position.think_shown = 0
        self._set_phase(game, "done")
        self._multi_dirty = True
        if self.mode == "fast" and self.skip_round is None:
            self._fast_notices(game)

    def _fast_notices(self, game):
        """Fast mode: highlights only (6.8), as notices that open the replay."""
        record = game.record
        loser = {"1-0": "b", "0-1": "w"}.get(record["result"])
        highlight = ("sacrifice", "reversal", "brilliancy", "upset", "giant_kill", "succession")
        events = {(e["kind"], e["ply"]): e for e in record.get("cm_events") or []}
        for line in record.get("cm_lines") or []:
            kind = line["kind"]
            if kind == "blunder":
                event = events.get(("blunder", line["ply"])) or {}
                if line["side"] != loser or int((event.get("data") or {}).get("loss_cp") or 0) < 300:
                    continue
            elif kind not in highlight:
                continue
            self._notice("highlight", line["text"], game.slot.job_id, line["ply"])

    def _emit_comments(self, game, lines):
        for line in lines:
            self._emit(f"live:{game.slot.job_id}", views.comment_message(game, line))
            if line.get("level") == "big" and self.mode == "watch":
                self._notice("comment", line["text"], game.slot.job_id, line["ply"])

    def _note_done(self, job_id, record=None):
        """The replay list entry of a game whose broadcast is over."""
        result = self.results.get(job_id)
        slot = self.slots.get(job_id)
        if result is None or slot is None:
            return
        kinds = self._kinds.get(job_id)
        if record is not None and record.get("cm_lines") is not None:
            kinds = sorted({line["kind"] for line in record["cm_lines"]})
        meta = slot.job.get("meta") or {}
        self._done_info[job_id] = {
            "gid": job_id, "number": slot.number, "round": self.round_of.get(job_id, 0),
            "division": meta.get("division"), "board": meta.get("board"), "game_no": slot.game_no,
            "white": slot.white, "black": slot.black, "result": result.result,
            "termination": result.termination, "plies": result.plies, "kinds": list(kinds or []),
        }

    # -- the virtual clock ----------------------------------------------------------------

    def _current_games(self, rnd):
        """The game of each match that is on air or next (None when the
        match is over)."""
        out = []
        for _match, games in rnd.matches:
            current = next((g for g in games if g.position.phase != "done"), None)
            if current is not None:
                out.append(current)
        return out

    def _time_to_next(self):
        rnd = self.round
        if rnd is None or self.finished:
            return None
        if rnd.phase == "intro":
            return max(0.0, self.lengths.round_intro - rnd.timer)
        if rnd.phase == "outro":
            if rnd.timer >= rnd.outro_ms:
                return None
            return max(0.0, rnd.outro_ms - rnd.timer)
        if rnd.phase != "live":
            return None
        best = None
        for game in self._current_games(rnd):
            phase = game.position.phase
            if phase == "pregame":
                due = self.lengths.pregame - game.timer
            elif phase == "postgame":
                due = self.lengths.postgame - game.timer
            elif phase == "live":
                if game.position.visible_ply >= game.plies:
                    due = 0.0
                else:
                    pause, thinks = self._pause_for(game)
                    shown = game.position.think_shown
                    due = (thinks[shown] if shown < len(thinks) else pause) - game.timer
            elif phase == "scheduled" and self.skip_round != rnd.index:
                # The match's next game has not gone to its pre-game yet
                # (a round entered in the fast mode, then the watch mode):
                # due at once, `_fire` moves it on.
                due = 0.0
            else:
                continue
            due = max(0.0, due)
            best = due if best is None else min(best, due)
        return best

    def _add_time(self, ms):
        rnd = self.round
        if rnd is None:
            return
        self.vt_ms += ms
        if rnd.phase in ("intro", "outro"):
            rnd.timer += ms
            return
        if rnd.phase == "live":
            for game in self._current_games(rnd):
                if game.position.phase in ("pregame", "live", "postgame"):
                    game.timer += ms

    def _fire(self):
        rnd = self.round
        if rnd.phase == "intro":
            if rnd.timer >= self.lengths.round_intro:
                self._enter_live(rnd)
            return
        if rnd.phase == "outro":
            if rnd.timer >= rnd.outro_ms:
                self._after_round(rnd)
            return
        if rnd.phase != "live":
            return
        for _match, games in rnd.matches:
            for index, game in enumerate(games):
                phase = game.position.phase
                if phase == "done":
                    continue
                if phase == "scheduled":
                    if index == 0 or games[index - 1].position.phase == "done":
                        self._set_phase(game, "pregame")
                    break
                if phase == "pregame" and game.timer >= self.lengths.pregame and game.record is not None:
                    self._set_phase(game, "live")
                if game.position.phase == "live":
                    self._play_due(game)
                if game.position.phase == "postgame" and game.timer >= self.lengths.postgame:
                    self._set_phase(game, "done")
                    if index + 1 < len(games):
                        self._set_phase(games[index + 1], "pregame")
                break
        if self._round_done(rnd):
            self._enter_outro(rnd, self.lengths.round_outro)

    def _play_due(self, game):
        while game.position.phase == "live":
            if game.position.visible_ply >= game.plies:
                self._set_phase(game, "postgame")
                return
            pause, thinks = self._pause_for(game)
            while game.position.think_shown < len(thinks) and thinks[game.position.think_shown] <= game.timer:
                self._emit(f"live:{game.slot.job_id}", views.think_message(game, game.position.think_shown))
                game.position.think_shown += 1
                self._changed.add(game.slot.job_id)
            if game.timer < pause:
                return
            game.timer -= pause
            self._reveal_move(game)

    def _advance(self, budget_ms):
        self._budget = budget_ms
        self._consumed = 0.0
        guard = 0
        while guard < 100000:
            guard += 1
            if self.clock_state() != "running" or self.round is None:
                return
            due = self._time_to_next()
            if due is None:
                return
            left = budget_ms - self._consumed
            if due > left:
                self._add_time(left)
                self._consumed = budget_ms
                return
            self._add_time(due)
            self._consumed += due
            self._fire()

    # -- revealing without the clock -------------------------------------------------------

    def _reveal_ready(self, rnd):
        """Reveals the computed games of a round in game order (fast mode,
        skipped round). Returns True when the round is complete."""
        changed = False
        for _match, games in rnd.matches:
            for game in games:
                if game.position.phase == "done":
                    continue
                if game.record is None:
                    game.record = self.records.get(game.slot.job_id)
                if game.record is None and self.scheduler.is_done(game.slot.job_id):
                    self._load_records(rnd)
                if game.record is None or "cm_lines" not in game.record:
                    break
                self._reveal_all(game)
                changed = True
        return self._round_done(rnd), changed

    def _run_fast(self):
        guard = 0
        while guard < 1000 and not self.finished:
            guard += 1
            if self.round is None or (self.waiting_next and self.round.phase in ("outro", "live")):
                index = self.round_index + 1
                if not self._start_round(index, with_intro=False):
                    return
            rnd = self.round
            if rnd.phase == "intro":
                self._enter_live(rnd)
            if rnd.phase == "outro":
                self._after_round(rnd)
                continue
            if rnd.phase != "live":
                return
            complete, _ = self._reveal_ready(rnd)
            if not complete:
                return
            self._notice("round_end", f"{rnd.round.label} 끝")
            self._after_round(rnd)
            if self.mode != "fast":
                return

    def _run_skip(self):
        rnd = self.round
        if rnd is None or rnd.index != self.skip_round:
            self.skip_round = None
            return
        if rnd.phase == "intro":
            self._enter_live(rnd)
        if rnd.phase != "live":
            return
        complete, _ = self._reveal_ready(rnd)
        if complete:
            self._enter_outro(rnd, self.lengths.skip_outro)

    # -- clock state ------------------------------------------------------------------------

    def _viewers_ok(self):
        return self.assume_viewer or self.viewer_count > 0

    def _waiting(self):
        if not self.started or self.finished:
            return False
        if self.round is None or self.waiting_next:
            return True
        if self.mode == "watch" and self.round.phase == "live" and not self._computed(self.round):
            return True
        return False

    def clock_state(self):
        return machine.clock_state(
            self.started, self.finished, self._waiting(), self.paused, self._viewers_ok(), self.mode
        )

    # -- the computing gate --------------------------------------------------------------------

    def _gate_rounds(self):
        current = max(self.round_index, 0)
        if self.mode == "fast" and self.started and not self.finished:
            first = current if current >= 1 else 1
            return list(range(first, min(self.round_count, first + 2) + 1))
        if self.finished:
            return []
        if current < 1:
            return [1] if self.round_count >= 1 else []
        return [r for r in (current, current + 1) if r <= self.round_count]

    def _feed_gate(self):
        wanted = []
        for index in self._gate_rounds():
            rnd = self.round if self.round is not None and self.round.index == index else self._peek_round(index)
            if rnd is None:
                continue
            for game in rnd.games():
                wanted.append(game.slot)
        wanted.sort(key=lambda s: (self.round_of.get(s.job_id, 0), s.game_no, s.job["meta"].get("division", 0),
                                   s.job["meta"].get("board", 0)))
        self.scheduler.paused = self.mode == "fast" and self.paused
        self.scheduler.want([slot.job for slot in wanted])

    def compute_progress(self):
        """(computed, total) of the next round to be shown (counts only)."""
        if self.finished:
            return 0, 0
        if self.round is None or self.waiting_next:
            index = self.round_index + 1
        elif self.mode == "watch" and not self._computed(self.round):
            index = self.round.index
        else:
            index = self.round_index + 1
        rnd = self._peek_round(index) if index != self.round_index else self.round
        if rnd is None:
            return 0, 0
        return self.scheduler.progress([g.slot.job_id for g in rnd.games()])

    def _stop_computing(self, reason, kind):
        stop = getattr(self.scheduler, "stop", None)
        if stop is not None:
            stop(reason, kind)
        else:
            self.scheduler.stop_reason = reason
            self.scheduler.stop_kind = kind

    def _report_computing(self):
        """Computing problems to the terminal (counts and causes only)."""
        take = getattr(self.scheduler, "take_reports", None)
        for line in (take() if take is not None else []):
            self.log(line)
        failed = self.scheduler.failed_count()
        if failed > self._failed_reported:
            self.log(f"error: {failed} game(s) could not be computed; '다시 시도' on the control screen plays "
                     "them again")
        self._failed_reported = failed

    def error_counts(self):
        kind = getattr(self.scheduler, "stop_kind", None)
        stopped = self.scheduler.stop_reason is not None
        retryable = getattr(self.scheduler, "retryable", None)
        return {
            "failed": self.scheduler.failed_count(),
            "stopped": stopped,
            "stop_kind": kind if stopped else None,
            "stop_text": STOP_TEXT.get(kind, STOP_TEXT[None]) if stopped else None,
            "retryable": bool(retryable()) if retryable is not None else bool(self.scheduler.failed_count()),
        }

    # -- computed results ---------------------------------------------------------------------------

    def _collect(self):
        for job, outcome in self.scheduler.pump(0):
            result = outcome["result"]
            job_id = job["job_id"]
            slot = self.slots.get(job_id)
            if slot is None:
                continue
            expected = (self.source.profile_hash(slot.white), self.source.profile_hash(slot.black))
            if (result["white_hash"], result["black_hash"]) != expected:
                self._stop_computing("a computed game does not carry the league's profile hashes", "profile_hash")
                continue
            self.records[job_id] = result
            self.results[job_id] = self._game_result(slot, result)
            run_id = self.source.run_id
            self.writer.submit(lambda store, r=result, run=run_id: store.save_game(run, r))
            for rnd in [self.round] + list(self.upcoming.values()):
                if rnd is None or isinstance(rnd, (NoMoreRounds, NotReady)):
                    continue
                for game in rnd.games():
                    if game.slot.job_id == job_id:
                        game.record = result
        self._annotate()

    # -- commentary (12.2, 12.5) -------------------------------------------------------------

    def _annotate(self):
        """Makes the derived events and commentary of computed games whose
        earlier games (by number) are all computed: the live Elo before the
        game and the first-win history need them. Saved through the writer;
        a game made with other templates is made again while it is not
        on air yet."""
        pending = []
        for job_id, record in self.records.items():
            stale = record.get("cm_digest") not in (None, self.templates.digest)
            if "cm_lines" in record and not (stale and self._unshown(job_id)):
                continue
            slot = self.slots.get(job_id)
            if slot is not None:
                pending.append(slot)
        if not pending:
            return
        computed = {r.number for r in self.results.values()}
        missing = sorted(slot.number for slot in self.slots.values() if slot.number not in computed)
        frontier = missing[0] if missing else None
        results = list(self.results.values())
        run_id = self.source.run_id
        for slot in sorted(pending, key=lambda sl: sl.number):
            if frontier is not None and slot.number > frontier:
                continue
            record = self.records[slot.job_id]
            ctx = self._game_context(slot, results)
            out = commentary.generate(record, ctx, self.templates)
            events = [item for item in out["items"] if item["kind"] in commentary.EVENT_KINDS]
            record["cm_events"] = events
            record["cm_lines"] = out["lines"]
            record["cm_digest"] = self.templates.digest
            self.skipped_lines += out["skipped"]
            derived = commentary.detect.derived_events(out["items"])
            lines = out["lines"]
            self.writer.submit(
                lambda store, j=slot.job_id, d=derived, ls=lines: statemod.save_commentary(store, run_id, j, d, ls)
            )
            self._changed.add(slot.job_id)

    def _unshown(self, job_id):
        position = self.positions.get(job_id)
        return position is None or position.phase == "scheduled"

    def _game_context(self, slot, results):
        earlier = [r for r in results if r.number < slot.number]
        book = self.source.ratings(earlier)
        source = self.source
        number = slot.number
        return commentary.GameContext(
            white=self.players_public.get(slot.white) or {"key": slot.white, "name": slot.white},
            black=self.players_public.get(slot.black) or {"key": slot.black, "name": slot.black},
            elo=(book.rating(slot.white), book.rating(slot.black)),
            budgets=self.source.job_budgets(slot.job),
            seed=int(slot.job.get("seed") or 0),
            opening_fen=(slot.job.get("opening") or {}).get("fen"),
            first_win=lambda winner, loser: source.first_win(winner, loser, number, results),
        )

    def _trim_records(self):
        keep = set()
        current = self.round_index
        for job_id in self.records:
            if self.round_of.get(job_id, 0) >= current - 1:
                keep.add(job_id)
        for job_id in list(self.records):
            if job_id not in keep:
                del self.records[job_id]

    # -- shown results, standings --------------------------------------------------------------------

    def _shown_changed(self, emit=True):
        shown = gate.shown_results(self.results.values(), self.positions)
        self._shown = shown
        self._book = self.source.ratings(shown)
        self._standings = self.source.standings("league", shown)
        self._update_stakes()
        last = self.round_index
        if self.round is not None and not all(g.position.result_visible for g in self.round.games()):
            in_round = [r for r in shown if r.round == last]
            scope = f"{last - 1}라운드까지, {last}라운드는 끝난 {len(in_round)}판 반영" if last > 1 else \
                f"{last}라운드의 끝난 {len(in_round)}판 반영"
        else:
            scope = f"{last}라운드까지" if last else "아직 끝난 판이 없습니다"
        self._standings_msg = views.standings_message(self._standings, self._book, shown, scope)
        if emit:
            self._emit("standings", self._standings_msg)

    def _update_stakes(self):
        """What is at stake in the current round's matches, from the shown
        table (the director's first item, the round message)."""
        if self.round is None or self._standings is None:
            self._stakes = {}
            return
        try:
            self._stakes = self.source.stakes(self.round.round, self._standings) or {}
        except Exception:  # noqa: BLE001 - a source without stakes
            self._stakes = {}

    def _ctx(self):
        if self._book is None:
            self._book = self.source.ratings([])
        return views.ViewContext(
            self.source, self.players_public, self._book, self.mode, shown=self._shown, stakes=self._stakes,
            focus=(self.focus or {}).get("gid"), settings=self.settings,
        )

    # -- control -------------------------------------------------------------------------------------

    def command(self, action, value=None):
        """Queues a control command (from the HTTP threads)."""
        self._commands.put((action, value))
        self.wake()

    def _drain_commands(self):
        while True:
            try:
                action, value = self._commands.get_nowait()
            except queue.Empty:
                return
            self._apply(action, value)

    def test_truth(self, timeout=5.0):
        """Test hook (--test-hooks only): the true position of every game
        and what was computed, read in the room thread at the start of a
        step (that is, as published)."""
        holder = {"event": threading.Event(), "value": None}
        self.command("truth", holder)
        holder["event"].wait(timeout)
        return holder["value"]

    def _truth(self):
        positions = {}
        for job_id, position in self.positions.items():
            positions[job_id] = {"phase": position.phase, "visible_ply": position.visible_ply,
                                 "round": self.round_of.get(job_id, 0)}
        computed = {}
        for job_id, result in self.results.items():
            computed[job_id] = {"result": result.result, "termination": result.termination, "plies": result.plies,
                                "round": result.round}
        for job_id, record in self.records.items():
            if job_id in computed:
                computed[job_id]["san"] = [m.get("san") for m in record.get("moves") or []]
                computed[job_id]["lines"] = [line["text"] for line in record.get("cm_lines") or []]
        return {
            "round": self.round_index, "round_phase": self.round_phase(), "mode": self.mode,
            "clock": self.clock_state(), "positions": positions, "computed": computed,
            "focus": (self.focus or {}).get("gid"), "skipped_lines": self.skipped_lines,
            "switches": [list(item) for item in self.director.switches[-50:]],
        }

    def _apply(self, action, value):
        if action == "truth":
            value["value"] = self._truth()
            value["event"].set()
            return
        self._dirty_state = True
        if action == "start":
            if not self.started:
                self.started = True
                self.source.start()
                self.waiting_next = self.round is None
                self.log("the league was started")
        elif action == "pause":
            self.paused = True
        elif action == "resume":
            self.paused = False
        elif action == "skip_round":
            if self.started and self.round is not None and not self.finished and self.round.phase in ("intro", "live"):
                self.skip_round = self.round.index
        elif action == "skip_competition":
            if self.started and not self.finished:
                self.fast_until = self.round.round.competition if self.round is not None else "league"
                self.mode = "fast"
        elif action == "mode":
            if value in machine.MODES and value != self.mode:
                self.mode = value
                self.fast_until = None
                self.log(f"mode: {value}")
        elif action == "retry":
            self.scheduler.retry_failed()

    # -- messages and snapshots ----------------------------------------------------------------------

    def _emit(self, channel, message):
        self._out.append((channel, message))

    def _notice(self, kind, text, gid=None, ply=None):
        msg = {"type": "notice", "kind": kind, "text": text}
        if gid is not None:
            msg["gid"] = gid
            msg["ply"] = ply
        self.notices.append(msg)
        self._emit("notices", msg)

    def _direct(self):
        if self.mode != "watch":
            return
        choice = self.director.choose(self.round, self._stakes, self._book, self.players_public, self.vt_ms)
        if choice is not None:
            gid, reason = choice
            self.focus = {"type": "focus", "gid": gid, "reason": reason}
            self._emit("state", self.focus)
            self._emit("multi", {"type": "focus", "gid": gid, "reason": reason})

    def _build_snapshot(self):
        ctx = self._ctx()
        previous = self._snapshot or {}
        games = dict(previous.get("games") or {})
        live = []
        if self.round is not None:
            live.extend(self.round.games())
        for game in live:
            gid = game.slot.job_id
            if gid in self._changed or gid not in games:
                games[gid] = views.game_view(game, ctx)
        listed = set()
        for game in live:
            if gate.game_listed(game.position, self.mode, True):
                listed.add(game.slot.job_id)
        for gid in list(games):
            if gid not in listed and self.round_of.get(gid) == self.round_index:
                del games[gid]
        for gid in list(games):
            if self.round_of.get(gid, 0) < self.round_index - 1:
                del games[gid]
        archive = frozenset(
            job_id for job_id, position in self.positions.items()
            if position.phase == "done" and job_id not in games
        )
        return {
            "state": self._last_state,
            "focus": self.focus,
            "control": self._last_control,
            "round": self._round_msgs.get(self.round_index) if self.round is not None else None,
            "rounds": dict(self._round_msgs),
            "multi": views.multi_message(self.round, ctx),
            "standings": getattr(self, "_standings_msg", None),
            "notices": tuple(self.notices),
            "games": games,
            "archive": archive,
            "done": tuple(sorted(self._done_info.values(), key=lambda d: d["number"])),
            "players": list(self.players_public.values()),
            "source": gate.public_source(self.info),
            "ctx": ctx,
        }

    def _publish(self):
        state = views.state_message(self)
        if state != self._last_state:
            self._last_state = state
            self._emit("state", state)
        control = views.control_message(self)
        if control != self._last_control:
            self._last_control = control
            self._emit("control", control)
        if self.round is not None and (self._changed or self._round_dirty):
            self._round_msgs[self.round.index] = views.round_message(self.round, self._ctx())
            if self._round_dirty:
                self._emit("round", self._round_msgs[self.round.index])
        self._round_dirty = False
        if self._multi_dirty:
            # A new round, or games revealed at once: the boards anew.
            self._multi_dirty = False
            self._emit("multi", views.multi_message(self.round, self._ctx()))
        if not self._out and self._snapshot is not None and not self._changed:
            self._mark_published()
            return
        snapshot = self._build_snapshot()
        if self.hub is not None:
            self.hub.publish(self._out, snapshot)
        self._out = []
        self._changed = set()
        self._snapshot = snapshot
        self._mark_published()

    def _position_row(self, game):
        return (game.slot.job_id, game.round_index, game.position.phase, int(game.timer),
                game.position.visible_ply, game.done_seq)

    def _mark_published(self):
        """What the screens now have: the only position `_persist` saves."""
        rnd = self.round
        self._pub_state = {
            "mode": self.mode,
            "paused": self.paused,
            "started": self.started,
            "round": self.round_index,
            "phase": "finished" if self.finished else (rnd.phase if rnd is not None else "none"),
            "phase_ms": int(rnd.timer) if rnd is not None else 0,
        }
        for job_id in self._dirty_games:
            game = self._find(job_id)
            if game is not None:
                self._pub_rows[job_id] = self._position_row(game)

    def snapshot(self):
        return self._snapshot

    def published_state(self):
        """The last `state` message (safe to read from other threads)."""
        return self._last_state or {}

    # -- the broadcast position ------------------------------------------------------------------------

    def _persist(self, now, force=False):
        if not (self._dirty_games or self._dirty_state):
            return
        due = self._last_save is None or now - self._last_save >= SAVE_INTERVAL_S
        if not (force or due or self._phase_changed):
            return
        if self._pub_state is None:
            return
        state = dict(self._pub_state)
        rows = [self._pub_rows[job_id] for job_id in self._dirty_games if job_id in self._pub_rows]
        key = self.source.key
        run_id = self.source.run_id
        self.writer.submit(lambda store: statemod.save_position(store, key, state, rows, run_id))
        self._dirty_games = set()
        self._pub_rows = {}
        self._recent_games = {}
        self._dirty_state = False
        self._phase_changed = False
        self._last_save = now

    def _find(self, job_id):
        if self.round is not None:
            for game in self.round.games():
                if game.slot.job_id == job_id:
                    return game
        return self._recent_games.get(job_id)

    # -- one step -------------------------------------------------------------------------------------

    def step(self, now=None):
        try:
            self._step(now)
        except Exception:
            # Nothing more is revealed until a step publishes again.
            self._failing = True
            raise

    def _step(self, now):
        now = self.monotonic() if now is None else now
        dt = 0.0 if self._last_now is None else max(0.0, now - self._last_now)
        self._last_now = now
        self._step_wall = self.wall() * 1000.0
        self._drain_commands()
        self._collect()
        if self.hub is not None:
            self.viewer_count = self.hub.viewers()
        if self.started and not self.finished and not self._failing:
            if self.mode == "fast" and not self.paused:
                self._run_fast()
            else:
                if self.round is None or self.waiting_next:
                    index = self.round_index + 1
                    nxt = self._peek_round(index)
                    if nxt is None and index > self.round_count:
                        self._finish()
                    elif nxt is not None and self._computed(nxt) and not self.paused:
                        self._start_round(index, with_intro=True)
                if self.skip_round is not None:
                    self._run_skip()
                if self.clock_state() == "running":
                    self._advance(dt * self.speed * 1000.0)
        self._feed_gate()
        self._collect()
        self._report_computing()
        self._direct()
        self._publish()
        if self._failing:
            # Publishing works again: the clock goes on from the next step.
            self._failing = False
            if ROOM_ERROR_TEXT in self.warnings:
                self.warnings.remove(ROOM_ERROR_TEXT)
            self._dirty_state = True
        self._persist(now)

    def next_wake_s(self):
        """Real seconds until something becomes due (at most 1 s: viewer
        changes and saving are checked every second)."""
        best = 1.0
        if self.mode == "watch" and self.clock_state() == "running":
            due = self._time_to_next()
            if due is not None:
                best = min(best, due / max(self.speed, 1e-9) / 1000.0)
        retry = self.scheduler.next_retry_in()
        if retry is not None:
            best = min(best, retry)
        return max(0.0, best)

    # -- the thread ------------------------------------------------------------------------------------

    def wake(self):
        with self._cond:
            self._woken = True
            self._cond.notify()

    def start_thread(self):
        self._thread = threading.Thread(target=self._loop, name="cec-room", daemon=True)
        self._thread.start()

    def _loop(self):
        while not self._stop:
            wait = 1.0
            try:
                self.step()
                wait = self.next_wake_s()
            except Exception as exc:  # noqa: BLE001 - the room must not die silently
                self._failed_step(exc)
            with self._cond:
                if not self._woken and not self._stop:
                    self._cond.wait(wait)
                self._woken = False

    def _failed_step(self, exc):
        """A step raised: the broadcast clock stands still until a step
        publishes again (nothing is revealed that no screen got), the error
        goes to the terminal once per kind and to the control screen."""
        import traceback

        self._failing = True
        self.step_errors += 1
        text = "".join(traceback.format_exception(exc))
        key = text.strip().splitlines()[-1] if text.strip() else repr(exc)
        if key not in self._errors_logged:
            self._errors_logged.add(key)
            self.log("error in the broadcast room: " + text)
        if ROOM_ERROR_TEXT not in self.warnings:
            self.warnings.append(ROOM_ERROR_TEXT)

    def stop(self, timeout=10.0):
        """Stops the thread and writes the broadcast position."""
        self._stop = True
        self.wake()
        if self._thread is not None:
            self._thread.join(timeout)
        # Only what was published is saved (the last step may have failed
        # between revealing and publishing).
        self._dirty_state = True
        self._persist(self.monotonic(), force=True)
