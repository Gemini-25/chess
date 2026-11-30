"""A robust UCI process wrapper.

One `UciEngine` owns one engine process. Output is read by a background
thread into a queue, so every wait has a wall-clock deadline (the watchdog)
and the death of the process is noticed at once. The same code runs on
Windows and Linux: no select(), no signals, only pipes and threads.

Besides standard UCI the wrapper speaks the CEC extension commands that the
runner needs from the referee process: `legal`, `status`, `fen`, `san`.

Failures are reported as `EngineFailure` with a `kind`:

    crash        the process ended, or its pipes broke
    no_response  no (complete) answer before the deadline
    protocol     an answer that cannot be understood
"""

import collections
import os
import queue
import subprocess
import threading
import time

from .config import ConfigError

# Centipawn equivalent of mate scores: "mate n" => MATE_CP - n.
MATE_CP = 32000
# Plain centipawn scores are clamped below every mate score.
MAX_PLAIN_CP = 31000

MAX_LINE_BYTES = 1 << 16
TRANSCRIPT_LINES = 60
# Intermediate info lines kept per search (the spectator shows them).
MAX_SEARCH_LINES = 32
SEARCH_LINE_PV = 16

STATUS_VALUES = (
    "ongoing",
    "checkmate",
    "stalemate",
    "draw_insufficient",
    "draw_50move",
    "draw_repetition",
)


# Engine processes started by this Python process and not yet closed.
_LIVE = set()
_LIVE_LOCK = threading.Lock()


def kill_all_engines():
    """Kills every engine process this Python process still has running
    (used when a batch worker has lost its parent)."""
    with _LIVE_LOCK:
        processes = list(_LIVE)
    for proc in processes:
        try:
            proc.kill()
        except OSError:
            pass


def watch_parent():
    """Initializer of pool workers (batch games, opening generation): when
    the parent process dies (killed, crashed), its workers must not stay
    behind with their engines. A daemon thread waits for the parent to end,
    stops the engines of the work in progress and ends the worker.
    `multiprocessing.parent_process()` works on Windows and Linux alike."""
    import multiprocessing

    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def wait():
        parent.join()
        kill_all_engines()
        os._exit(1)

    threading.Thread(target=wait, name="cec-parent-watch", daemon=True).start()


class EngineFailure(Exception):
    """An engine process failed; `kind` is crash, no_response or protocol."""

    def __init__(self, kind, message, name="engine", detail=""):
        super().__init__(f"{name}: {kind}: {message}")
        self.kind = kind
        self.message = message
        self.name = name
        self.detail = detail


def score_to_cp(kind, value):
    """Centipawn equivalent of a UCI score (same point of view)."""
    if kind == "mate":
        if value > 0:
            return MATE_CP - min(value, 999)
        if value < 0:
            return -(MATE_CP - min(-value, 999))
        return -MATE_CP
    if kind == "cp":
        return max(-MAX_PLAIN_CP, min(MAX_PLAIN_CP, value))
    return None


class SearchOutcome:
    """The answer to one `go`: bestmove plus the last info line before it,
    and the info lines that led there (`lines`)."""

    __slots__ = (
        "bestmove",
        "ponder",
        "depth",
        "score_kind",
        "score_value",
        "nodes",
        "pv",
        "strings",
        "notes",
        "info_lines",
        "lines",
        "elapsed",
    )

    def __init__(self):
        self.bestmove = None
        self.ponder = None
        self.depth = None
        self.score_kind = None
        self.score_value = None
        self.nodes = None
        self.pv = []
        # key=value pairs of all "info string" lines of this search.
        self.strings = {}
        # Raw text of the "info string" lines.
        self.notes = []
        self.info_lines = 0
        # Every info line with a node count, in output order (the last one
        # is the line the move was decided by): (depth, score kind, score
        # value, nodes, first 16 pv moves). At most MAX_SEARCH_LINES, the
        # earliest are dropped.
        self.lines = []
        self.elapsed = 0.0

    @property
    def cp(self):
        """Score in centipawns from the engine's point of view, or None."""
        return score_to_cp(self.score_kind, self.score_value)

    @property
    def mate(self):
        """Mate distance in moves (signed, engine's view), or None."""
        return self.score_value if self.score_kind == "mate" else None

    def __repr__(self):
        return (
            f"SearchOutcome(bestmove={self.bestmove!r}, depth={self.depth}, "
            f"score={self.score_kind} {self.score_value}, nodes={self.nodes})"
        )


def _to_int(text):
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


INFO_KEYWORDS = frozenset(
    (
        "depth",
        "seldepth",
        "time",
        "nodes",
        "pv",
        "multipv",
        "score",
        "currmove",
        "currmovenumber",
        "hashfull",
        "nps",
        "tbhits",
        "sbhits",
        "cpuload",
        "refutation",
        "currline",
        "wdl",
        "string",
    )
)


def parse_info(line):
    """Parses a non-string `info` line into a dict (None for other lines).

    Keys: depth, nodes, score_kind, score_value, bound, pv, multipv.
    """
    tokens = line.split()
    if not tokens or tokens[0] != "info":
        return None
    if len(tokens) > 1 and tokens[1] == "string":
        return None
    info = {}
    i = 1
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in ("depth", "seldepth", "nodes", "multipv", "time", "nps", "hashfull"):
            value = _to_int(tokens[i + 1]) if i + 1 < n else None
            if value is not None:
                info[tok] = value
            i += 2
        elif tok == "score":
            kind = tokens[i + 1] if i + 1 < n else None
            value = _to_int(tokens[i + 2]) if i + 2 < n else None
            if kind in ("cp", "mate") and value is not None:
                info["score_kind"] = kind
                info["score_value"] = value
            i += 3
            if i < n and tokens[i] in ("lowerbound", "upperbound"):
                info["bound"] = tokens[i]
                i += 1
        elif tok == "pv":
            j = i + 1
            while j < n and tokens[j] not in INFO_KEYWORDS:
                j += 1
            info["pv"] = tokens[i + 1 : j]
            i = j
        elif tok == "string":
            break
        else:
            i += 1
    return info


def parse_info_string(line):
    """Returns (text, {key: value}) of an `info string` line, else None."""
    if not line.startswith("info string"):
        return None
    text = line[len("info string") :].strip()
    pairs = {}
    for token in text.split():
        key, sep, value = token.partition("=")
        if sep and key and value:
            pairs[key] = value
    return text, pairs


class UciEngine:
    """One engine process spoken to over pipes."""

    def __init__(self, command, name="engine", cwd=None, startup_timeout=20.0, command_timeout=20.0):
        if isinstance(command, str):
            command = [command]
        self.command = [str(part) for part in command]
        self.name = name
        self.cwd = cwd
        self.startup_timeout = float(startup_timeout)
        self.command_timeout = float(command_timeout)
        self.id_name = ""
        self.id_author = ""
        # Declared options: lower-case name -> the declaration line.
        self.options = {}
        self.transcript = collections.deque(maxlen=TRANSCRIPT_LINES)
        self._proc = None
        self._lines = queue.Queue()
        self._stderr = collections.deque(maxlen=20)
        self._threads = []
        self._closed = False

    # -- process -----------------------------------------------------------

    def start(self):
        """Starts the process and completes the `uci` handshake."""
        if self._proc is not None:
            raise RuntimeError("engine already started")
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                bufsize=0,
                **kwargs,
            )
        except (OSError, ValueError) as exc:
            raise ConfigError(f"cannot start {self.name} ({self.command[0]}): {exc}") from exc
        with _LIVE_LOCK:
            _LIVE.add(self._proc)
        for target, stream in ((self._pump_out, self._proc.stdout), (self._pump_err, self._proc.stderr)):
            thread = threading.Thread(target=target, args=(stream,), daemon=True)
            thread.start()
            self._threads.append(thread)
        self._send("uci")
        deadline = time.monotonic() + self.startup_timeout
        while True:
            line = self._read(deadline)
            if line == "uciok":
                break
            if line.startswith("id name "):
                self.id_name = line[len("id name ") :].strip()
            elif line.startswith("id author "):
                self.id_author = line[len("id author ") :].strip()
            elif line.startswith("option name "):
                rest = line[len("option name ") :]
                name = rest.split(" type ")[0].strip()
                self.options[name.lower()] = line
        return self

    def _pump_out(self, stream):
        try:
            while True:
                raw = stream.readline(MAX_LINE_BYTES)
                if not raw:
                    break
                self._lines.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _pump_err(self, stream):
        try:
            while True:
                raw = stream.readline(MAX_LINE_BYTES)
                if not raw:
                    break
                self._stderr.append(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass

    @property
    def alive(self):
        return self._proc is not None and self._proc.poll() is None

    @property
    def returncode(self):
        return None if self._proc is None else self._proc.poll()

    def _diagnostics(self):
        parts = []
        code = self.returncode
        if code is not None:
            parts.append(f"exit code {code}")
        if self._stderr:
            parts.append("stderr: " + " | ".join(list(self._stderr)[-5:]))
        tail = list(self.transcript)[-8:]
        if tail:
            parts.append("last lines: " + " || ".join(tail))
        return "; ".join(parts)

    def _fail(self, kind, message):
        return EngineFailure(kind, message, self.name, self._diagnostics())

    def _send(self, line):
        if self._proc is None or self._closed:
            raise self._fail("crash", "engine is not running")
        self.transcript.append("> " + line[:200])
        try:
            self._proc.stdin.write((line + "\n").encode("utf-8"))
            self._proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise self._fail("crash", f"cannot write to the engine ({exc})") from exc

    def _read(self, deadline):
        """Next output line; raises on end of output or when time is up."""
        while True:
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    line = self._lines.get_nowait()
                else:
                    line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise self._fail("no_response", "no answer before the deadline") from None
            if line is None:
                # Keep the marker so that later reads fail the same way.
                self._lines.put(None)
                # Give the process a moment to report its exit code.
                if self._proc is not None:
                    try:
                        self._proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass
                raise self._fail("crash", "the engine closed its output")
            line = line.strip()
            if line:
                self.transcript.append("< " + line[:200])
                return line

    # -- standard UCI --------------------------------------------------------

    def has_option(self, name):
        return name.lower() in self.options

    def set_option(self, name, value=None):
        if value is None:
            self._send(f"setoption name {name}")
        else:
            if isinstance(value, bool):
                value = "true" if value else "false"
            self._send(f"setoption name {name} value {value}")

    def is_ready(self, timeout=None):
        """Sends `isready`; returns the `info string` texts seen before
        `readyok` (errors about options and profiles arrive this way)."""
        self._send("isready")
        deadline = time.monotonic() + (timeout if timeout is not None else self.command_timeout)
        notes = []
        while True:
            line = self._read(deadline)
            if line == "readyok":
                return notes
            parsed = parse_info_string(line)
            if parsed:
                notes.append(parsed[0])

    def new_game(self):
        self._send("ucinewgame")

    def set_position(self, fen=None, moves=()):
        base = "startpos" if not fen or fen == "startpos" else f"fen {fen}"
        if moves:
            self._send(f"position {base} moves {' '.join(moves)}")
        else:
            self._send(f"position {base}")

    def go(self, args="", timeout=None):
        """Sends `go <args>` and waits for `bestmove`."""
        self._send(f"go {args}".rstrip())
        start = time.monotonic()
        deadline = start + (timeout if timeout is not None else self.command_timeout)
        outcome = SearchOutcome()
        lines = collections.deque(maxlen=MAX_SEARCH_LINES)
        while True:
            line = self._read(deadline)
            if line.startswith("info"):
                parsed = parse_info_string(line)
                if parsed is not None:
                    outcome.notes.append(parsed[0])
                    outcome.strings.update(parsed[1])
                    continue
                info = parse_info(line)
                if info is None:
                    continue
                outcome.info_lines += 1
                if "nodes" in info:
                    # "The last info line before bestmove" wins.
                    outcome.nodes = info["nodes"]
                    outcome.depth = info.get("depth")
                    outcome.score_kind = info.get("score_kind")
                    outcome.score_value = info.get("score_value")
                    outcome.pv = info.get("pv", [])
                    lines.append(
                        (
                            outcome.depth,
                            outcome.score_kind,
                            outcome.score_value,
                            outcome.nodes,
                            list(outcome.pv[:SEARCH_LINE_PV]),
                        )
                    )
                continue
            if line.startswith("bestmove"):
                tokens = line.split()
                if len(tokens) < 2:
                    raise self._fail("protocol", "bestmove without a move")
                outcome.bestmove = tokens[1]
                if len(tokens) >= 4 and tokens[2] == "ponder":
                    outcome.ponder = tokens[3]
                outcome.elapsed = time.monotonic() - start
                outcome.lines = list(lines)
                return outcome
            # Anything else (stray replies) is ignored.

    def stop(self):
        self._send("stop")

    # -- CEC extensions ------------------------------------------------------

    def _query(self, command, timeout=None):
        """Sends an extension command and returns the tokens of its reply
        line (which starts with the command word)."""
        self._send(command)
        deadline = time.monotonic() + (timeout if timeout is not None else self.command_timeout)
        while True:
            line = self._read(deadline)
            if line == command or line.startswith(command + " "):
                return line.split()[1:]
            if line.startswith("info string unknown command"):
                raise self._fail("protocol", f"the engine does not know '{command}'")

    def legal(self, timeout=None):
        """Legal moves of the current position (sorted UCI strings)."""
        return self._query("legal", timeout)

    def status(self, timeout=None):
        tokens = self._query("status", timeout)
        if len(tokens) != 1 or tokens[0] not in STATUS_VALUES:
            raise self._fail("protocol", f"unexpected status reply {tokens!r}")
        return tokens[0]

    def fen(self, timeout=None):
        tokens = self._query("fen", timeout)
        if len(tokens) < 4:
            raise self._fail("protocol", f"unexpected fen reply {tokens!r}")
        return " ".join(tokens)

    def san(self, timeout=None):
        """SAN of every move since the base position."""
        return self._query("san", timeout)

    # -- shutdown ------------------------------------------------------------

    def close(self, timeout=2.0):
        """Asks the engine to quit, then makes sure the process is gone."""
        proc = self._proc
        if proc is None or self._closed:
            return
        self._closed = True
        if proc.poll() is None:
            try:
                proc.stdin.write(b"quit\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass
        try:
            proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._terminate(proc)
        with _LIVE_LOCK:
            _LIVE.discard(proc)
        for thread in self._threads:
            thread.join(timeout=2.0)
        for stream in (proc.stdout, proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def kill(self):
        """Ends the process at once (used after a failure)."""
        self.close(timeout=0.0)

    @staticmethod
    def _terminate(proc):
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5.0)
        except subprocess.TimeoutExpired:
            pass

    def __enter__(self):
        if self._proc is None:
            self.start()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False
