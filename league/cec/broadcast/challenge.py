"""The challenge (docs/m5-spectator.md 10.7): the user plays one league
player from a screen (PC or phone), without a time limit. Not a league game:
nothing goes to `games`, standings, ratings or player statistics.

- One challenge at a time. The screen that starts it gets a token (kept in
  sessionStorage); only that token moves or resigns. Other screens see
  "다른 화면에서 도전 중". No control rights are needed (spec: a phone can
  play).
- The opponent: the player's league profile and league budget (the league's
  B, family rate, calculation and talent multipliers, tournament `league`),
  started like a league game (`game.PlayerEngine`), on the node clock.
- The rules: a second engine process answers `legal`, `status`, `fen` and
  `san` (engine contract 3). The page only picks from the legal list; the
  server checks the move again.
- The end: checkmate, stalemate, insufficient material, 50 moves, threefold
  repetition, the league's ply cap, the user's resignation, an engine
  failure, or the owner screen gone for 10 minutes ("중단"). No referee
  adjudication and no evaluation is shown (it would be a hint).
- Every move is written through the writer to `ch_games` (the token in
  `bc_meta`), so a restarted server goes on with the same challenge. The
  engine starts again with an empty hash table and may then play another
  move than it would have (a challenge promises no replay).
- Seed: derive_seed(league seed, "challenge", challenge id).

Thread model: HTTP threads call `state`, `start`, `move`, `resign`, `seen`
(short, under one lock); one worker thread per challenge runs the engines.
"""

import json
import queue
import random
import secrets
import threading
import time

from ..game import BLACK, STARTPOS_FEN, WHITE, PlayerEngine, normalize_job, other
from ..seeds import derive_seed
from ..uci import EngineFailure, UciEngine

ABANDON_S = 600.0
TOKEN_KEY = "challenge_token"
DRAWS = ("stalemate", "draw_insufficient", "draw_50move", "draw_repetition")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class ChallengeError(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code
        self.text = text


class Challenge:
    """One game against a league player (state only; the manager runs it)."""

    def __init__(self, cid, player_key, user_color, seed, token, budget, moves=()):
        self.id = cid
        self.player_key = player_key
        self.user_color = user_color
        self.engine_color = other(user_color)
        self.seed = seed
        self.token = token
        self.budget = budget
        self.moves = list(moves)
        self.san = []
        self.fen = STARTPOS_FEN
        self.legal = []
        self.status = "ongoing"
        self.result = None
        self.termination = None
        self.thinking = False
        self.remaining = budget.get("base")
        self.error = None
        self.last_seen = time.monotonic()

    @property
    def over(self):
        return self.result is not None

    def side_to_move(self):
        return WHITE if len(self.moves) % 2 == 0 else BLACK

    def outcome(self):
        """win / loss / draw / aborted, from the user's side."""
        if self.result is None:
            return None
        if self.result == "*":
            return "aborted"
        if self.result == "1/2-1/2":
            return "draw"
        return "win" if (self.result == "1-0") == (self.user_color == WHITE) else "loss"


class ChallengeManager:
    def __init__(self, writer, source, config, players, log=None, monotonic=time.monotonic,
                 engine_factory=None, player_factory=None):
        self.writer = writer
        self.source = source
        self.config = config
        self.players = players  # {key: public player}
        self.log = log or (lambda text: None)
        self.monotonic = monotonic
        # Tests replace the engines (rules and player) with fakes.
        self.engine_factory = engine_factory or self._rules_engine
        self.player_factory = player_factory or self._player_engine
        self.lock = threading.Lock()
        self.current = None
        self._tasks = None
        self._thread = None
        self._stop = threading.Event()
        self.max_plies = int((config.adjudication or {}).get("max_plies", 500))

    # -- engines -------------------------------------------------------------------

    def _rules_engine(self):
        cfg = self.config.engine
        engine = UciEngine([self.config.engine_path], name="challenge:rules",
                           startup_timeout=float(cfg.get("startup_timeout_s", 20.0)),
                           command_timeout=float(cfg.get("command_timeout_s", 20.0)))
        engine.start()
        engine.new_game()
        engine.is_ready()
        return engine

    def _job(self, challenge):
        profile = self._profile(challenge.player_key)
        side = {"profile": profile}
        job = normalize_job(
            {"job_id": f"challenge/{challenge.id}", "white": side, "black": side, "seed": challenge.seed,
             "base_budget": self.source.base_budget, "tournament": "league", "referee_mode": "off"},
            self.config,
        )
        return job

    def _player_engine(self, challenge):
        job = self._job(challenge)
        color = challenge.engine_color
        player = PlayerEngine(color, job["white" if color == WHITE else "black"], job, self.config)
        player.start()
        return player

    def _profile(self, key):
        row = self.source._players.get(key)
        if row is None:
            raise ChallengeError("no_player", "그런 선수가 없습니다")
        return row["profile"]

    def budget_of(self, key):
        side = {"profile": self._profile(key)}
        budgets = self.source.job_budgets({"white": side, "black": side, "base_budget": self.source.base_budget,
                                           "tournament": "league"})
        return dict(budgets["white"], clock="node_clock")

    # -- resuming ------------------------------------------------------------------

    def restore(self):
        """Goes on with an unfinished challenge after a restart."""
        key = self.source.key

        def read(store):
            row = store.db.execute(
                "SELECT * FROM ch_games WHERE source = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1", (key,)
            ).fetchone()
            token = store.db.execute("SELECT value FROM bc_meta WHERE key = ?", (TOKEN_KEY,)).fetchone()
            return (dict(row) if row is not None else None), (token[0] if token is not None else None)

        row, token = self.writer.run(read)
        if row is None or token is None or row["player_key"] not in self.players:
            return None
        challenge = Challenge(row["id"], row["player_key"], row["user_color"], int(row["seed"]), token,
                              json.loads(row["budget_json"] or "{}"), (row["moves"] or "").split())
        self._begin(challenge)
        return challenge

    # -- the screens' side ---------------------------------------------------------

    def state(self, token=None):
        """What a screen may see (no evaluation, no engine lines)."""
        with self.lock:
            c = self.current
            if c is None:
                return {"type": "challenge", "active": False}
            owner = bool(token) and secrets.compare_digest(str(token), c.token)
            if owner:
                c.last_seen = self.monotonic()
            user_turn = not c.over and not c.thinking and c.side_to_move() == c.user_color
            return {
                "type": "challenge",
                "active": not c.over,
                "id": c.id,
                "owner": owner,
                "player": c.player_key,
                "user_color": c.user_color,
                "fen": c.fen,
                "moves": list(c.moves),
                "san": list(c.san),
                "check": bool(c.san and c.san[-1][-1:] in ("+", "#")),
                "turn": "user" if user_turn else ("engine" if not c.over else None),
                "legal": list(c.legal) if owner and user_turn else [],
                "result": c.result,
                "termination": c.termination,
                "outcome": c.outcome(),
                "budget": {"base": c.budget.get("base"), "inc": c.budget.get("inc")},
            }

    def start(self, player_key, color):
        if player_key not in self.players:
            raise ChallengeError("no_player", "그런 선수가 없습니다")
        if color not in ("w", "b", "random"):
            raise ChallengeError("bad_color", "색을 고르세요")
        with self.lock:
            if self.current is not None and not self.current.over:
                raise ChallengeError("busy", "다른 화면에서 도전 중입니다")
        if color == "random":
            color = random.SystemRandom().choice(("w", "b"))
        budget = self.budget_of(player_key)
        token = secrets.token_urlsafe(16)
        key = self.source.key
        created = _now()

        def insert(store):
            with store.db:
                cur = store.db.execute(
                    "INSERT INTO ch_games (source, player_key, user_color, budget_json, seed, moves, created_at) "
                    "VALUES (?, ?, ?, ?, 0, '', ?)",
                    (key, player_key, color, json.dumps(budget, sort_keys=True), created),
                )
                cid = cur.lastrowid
                seed = derive_seed(self.source.seed, "challenge", cid)
                store.db.execute("UPDATE ch_games SET seed = ? WHERE id = ?", (seed, cid))
                store.db.execute("INSERT OR REPLACE INTO bc_meta (key, value) VALUES (?, ?)", (TOKEN_KEY, token))
            return cid, seed

        cid, seed = self.writer.run(insert)
        challenge = Challenge(cid, player_key, color, seed, token, budget)
        self.log(f"challenge {cid} started")
        self._begin(challenge)
        return token

    def move(self, token, uci):
        with self.lock:
            c = self._owned(token)
            if c.over:
                raise ChallengeError("over", "끝난 도전입니다")
            if c.thinking or c.side_to_move() != c.user_color:
                raise ChallengeError("not_your_turn", "상대 차례입니다")
            if uci not in c.legal:
                raise ChallengeError("illegal", "둘 수 없는 수입니다")
            c.moves.append(uci)
            c.legal = []
            c.thinking = True  # the worker answers (rules, then the engine)
        self._tasks.put(("user_moved", c))

    def resign(self, token):
        with self.lock:
            c = self._owned(token)
            if c.over:
                return
            self._end(c, "0-1" if c.user_color == WHITE else "1-0", "resign")

    def _owned(self, token):
        c = self.current
        if c is None or not token or not secrets.compare_digest(str(token), c.token):
            raise ChallengeError("forbidden", "이 화면의 도전이 아닙니다")
        c.last_seen = self.monotonic()
        return c

    # -- the worker -----------------------------------------------------------------

    def _begin(self, challenge):
        self.close_worker()
        with self.lock:
            self.current = challenge
            challenge.thinking = True
        self._stop = threading.Event()
        self._tasks = queue.Queue()
        self._thread = threading.Thread(target=self._run, args=(challenge, self._tasks, self._stop),
                                        name="cec-challenge", daemon=True)
        self._thread.start()
        self._tasks.put(("begin", challenge))

    def _run(self, challenge, tasks, stop):
        rules = None
        player = None
        try:
            rules = self.engine_factory()
            player = self.player_factory(challenge)
            while not stop.is_set():
                try:
                    task, _c = tasks.get(timeout=1.0)
                except queue.Empty:
                    self._check_abandoned(challenge)
                    if challenge.over:
                        return
                    continue
                if task == "stop":
                    return
                self._advance(challenge, rules, player)
                if challenge.over:
                    return
        except (EngineFailure, OSError) as exc:
            self.log(f"challenge {challenge.id}: engine error: {getattr(exc, 'message', exc)}")
            with self.lock:
                if not challenge.over:
                    self._end(challenge, "*", "engine_error")
        finally:
            for engine in (player, rules):
                try:
                    if engine is not None:
                        engine.close()
                except Exception:  # noqa: BLE001
                    pass

    def _sync(self, challenge, rules):
        rules.set_position(STARTPOS_FEN, challenge.moves)
        status = rules.status()
        fen = rules.fen()
        san = rules.san()
        legal = rules.legal() if status == "ongoing" else []
        return status, fen, san, legal

    def _advance(self, challenge, rules, player):
        """After the start or a user move: the position, then the engine's
        moves until it is the user's turn or the game is over."""
        while True:
            status, fen, san, legal = self._sync(challenge, rules)
            with self.lock:
                challenge.fen, challenge.san, challenge.status = fen, san, status
                if challenge.over:
                    return
                self._save_moves(challenge)
                if self._finished(challenge, status):
                    return
                if challenge.side_to_move() == challenge.user_color:
                    challenge.legal = legal
                    challenge.thinking = False
                    return
                challenge.thinking = True
                remaining = challenge.remaining
            inc = int(challenge.budget.get("inc") or 0)
            clocks = {challenge.engine_color: (remaining, inc), challenge.user_color: None}
            outcome = player.think(STARTPOS_FEN, challenge.moves, clocks)
            with self.lock:
                if challenge.over:
                    return
                nodes = outcome.nodes or 0
                if outcome.bestmove not in legal:
                    self._end(challenge, "1-0" if challenge.user_color == WHITE else "0-1", "engine_error")
                    return
                if nodes > challenge.remaining:
                    self._end(challenge, "1-0" if challenge.user_color == WHITE else "0-1", "budget")
                    return
                challenge.remaining = challenge.remaining - nodes + inc
                challenge.moves.append(outcome.bestmove)

    def _finished(self, challenge, status):
        if status == "checkmate":
            loser = challenge.side_to_move()
            self._end(challenge, "0-1" if loser == WHITE else "1-0", "checkmate")
            return True
        if status in DRAWS:
            self._end(challenge, "1/2-1/2", status)
            return True
        if len(challenge.moves) >= self.max_plies:
            self._end(challenge, "1/2-1/2", "move_cap")
            return True
        return False

    def _check_abandoned(self, challenge):
        with self.lock:
            if not challenge.over and self.monotonic() - challenge.last_seen > ABANDON_S:
                self._end(challenge, "*", "abandoned")

    def _end(self, challenge, result, termination):
        """Under the lock."""
        challenge.result = result
        challenge.termination = termination
        challenge.thinking = False
        challenge.legal = []
        moves = " ".join(challenge.moves)
        cid = challenge.id
        ended = _now()

        def write(store):
            with store.db:
                store.db.execute(
                    "UPDATE ch_games SET moves = ?, result = ?, termination = ?, ended_at = ? WHERE id = ?",
                    (moves, result, termination, ended, cid),
                )
                store.db.execute("DELETE FROM bc_meta WHERE key = ?", (TOKEN_KEY,))

        self.writer.submit(write)
        self.log(f"challenge {cid} over: {result} ({termination})")
        if self._tasks is not None:
            self._tasks.put(("stop", challenge))

    def _save_moves(self, challenge):
        moves = " ".join(challenge.moves)
        cid = challenge.id
        self.writer.submit(lambda store: _save(store, cid, moves))

    def close_worker(self, timeout=5.0):
        if self._thread is not None:
            self._stop.set()
            if self._tasks is not None:
                self._tasks.put(("stop", None))
            self._thread.join(timeout)
            self._thread = None

    def close(self):
        """Shutdown: the engines stop; an unfinished challenge stays open in
        the database and goes on after the next start."""
        self.close_worker()


def _save(store, cid, moves):
    with store.db:
        store.db.execute("UPDATE ch_games SET moves = ? WHERE id = ?", (moves, cid))
