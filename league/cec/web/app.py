"""`python -m cec watch` and scripts/watch: the spectator, assembled
(docs/m5-spectator.md 4, 15).

    python -m cec watch [--quick] [--new] [--db FILE] [--divisions 1|2]
                        [--base-budget B] [--jobs N] [--host H] [--port P]
                        [--mode watch|fast] [--autostart] [--no-open]
    test and CI only:   [--assume-viewer] [--speed X] [--exit-after-round N]
                        [--exit-when-done] [--test-hooks] [--test-send-delay-ms MS]

Threads: main (start, Ctrl+C, keeping the PC awake, the shutdown order),
the broadcast room, the writer, the console, the HTTP threads, one send
thread per WebSocket screen, the hub's ticker; a spawn process pool for the
games. Terminal text is English (ASCII); screen text is Korean.
"""

import argparse
import os
import secrets
import threading
import time
import urllib.request
import webbrowser

from .. import exhibition
from ..batch import JobPool
from ..broadcast import playerstats
from ..broadcast.challenge import ChallengeManager
from ..broadcast import state as statemod
from ..broadcast import views
from ..broadcast.room import Room
from ..build import engine_build_info
from ..config import REPO_ROOT, Config, ConfigError, ScreenSettings
from ..scheduler import Scheduler
from ..writer import Writer
from . import netinfo, qr, windiag
from .console import Console, qr_lines
from .hub import Hub, is_loopback
from .server import Security, bind_server

TAG = "watch"
PORT_TRIES = 11
DEFAULT_DIR = os.path.join(REPO_ROOT, "data", "watch")


def build_parser():
    p = argparse.ArgumentParser(prog="python -m cec watch", description="CEC spectator: the exhibition league, live")
    p.add_argument("--config", default=None, help="path to league.toml")
    p.add_argument("--db", default=None, help="database (default data/watch/exhibition.sqlite, --quick: quick.sqlite)")
    p.add_argument("--new", action="store_true", help="start a new exhibition league in the database")
    p.add_argument("--quick", action="store_true", help="six players, B 2,000, a database of its own")
    p.add_argument("--divisions", type=int, choices=(1, 2), default=None, help="1: the first division only")
    p.add_argument("--base-budget", type=int, default=None, help="B of a new league (with --new or a new file)")
    p.add_argument("--jobs", type=int, default=None, help="concurrent games (default: [run] concurrency)")
    p.add_argument("--host", default=None, help="listen address (default [screen] host, 0.0.0.0)")
    p.add_argument("--port", type=int, default=None, help="first port to try (default [screen] port, 8765)")
    p.add_argument("--mode", choices=("watch", "fast"), default=None, help="watch (default) or fast")
    p.add_argument("--autostart", action="store_true", help="start the league without the start button")
    p.add_argument("--no-open", action="store_true", help="do not open a browser")
    p.add_argument("--assume-viewer", action="store_true", help="(tests) broadcast without a watching screen")
    p.add_argument("--speed", type=float, default=1.0, help="(tests) virtual time speed")
    p.add_argument("--exit-after-round", type=int, default=None, help="(tests) stop after N rounds")
    p.add_argument("--exit-when-done", action="store_true",
                   help="(tests, measurements) stop the server once every round has been broadcast")
    p.add_argument("--test-hooks", action="store_true", help="(tests) test endpoints on loopback")
    p.add_argument("--test-send-delay-ms", type=int, default=0, help="(tests) delay line for WebSocket frames")
    return p


# -- the API the HTTP handlers call -----------------------------------------------------------


class Api:
    """Answers of the REST routes and the per-screen messages, all taken
    from the room's snapshot (gated) or read through views.py."""

    def __init__(self, room, hub, writer, source, db_path, screen, notes):
        self.room = room
        self.hub = hub
        self.writer = writer
        self.source = source
        self.db_path = db_path
        self.screen = screen
        self.notes = notes
        self.nonce = secrets.token_hex(8)
        self.port = None
        self.detected = []
        self._detected_at = None
        self.challenge = None  # the challenge manager (set by the app)
        self._stats = {}
        self._stats_lock = threading.Lock()

    # -- addresses ---------------------------------------------------------------------

    def addresses(self):
        now = time.monotonic()
        if self._detected_at is None or now - self._detected_at > 30:
            self.detected = netinfo.phone_addresses()
            self._detected_at = now
        out = []
        public = (self.screen.get("public_host") or "").strip()
        if public:
            out.append(public)
        for address in reversed(list(self.hub.phone_local)):
            if address not in out and netinfo.usable(address):
                out.append(address)
        for address in self.detected:
            if address not in out:
                out.append(address)
        return [f"http://{a}:{self.port}/" for a in out]

    def qr_svg(self, index):
        addresses = self.addresses()
        if not 0 <= index < len(addresses):
            return None
        return qr.svg(qr.encode(addresses[index]))

    # -- answers -------------------------------------------------------------------------

    def _snapshot(self):
        return self.hub.snapshot_now()[0] or {}

    def hello(self, control, remote):
        return {
            "type": "hello",
            "protocol": views.PROTOCOL,
            "t": round(time.time() * 1000),
            "control": control,
            "loopback": is_loopback(remote),
            "password": bool(self.screen.password),
            "addresses": self.addresses(),
            "source": self.room.source_label,
            "epoch": self.nonce,
        }

    def state(self, control, remote):
        snap = self._snapshot()
        return {
            "state": snap.get("state"),
            "focus": snap.get("focus"),
            "control": control,
            "loopback": is_loopback(remote),
            "password": bool(self.screen.password),
            "source": snap.get("source"),
        }

    def control_state(self):
        return self._snapshot().get("control")

    def round(self, index):
        rounds = self._snapshot().get("rounds") or {}
        message = rounds.get(index)
        if message is None and index in rounds:
            message = None
        return message

    def game(self, gid):
        snap = self._snapshot()
        view = (snap.get("games") or {}).get(gid)
        if view is not None:
            return view
        if gid in (snap.get("archive") or ()):
            slot = self.room.slots.get(gid)
            if slot is None:
                return None
            return views.archived_game(
                self.db_path, self.source.run_id, gid, slot, snap["ctx"], self.room.round_of.get(gid, 0)
            )
        return None

    def standings(self):
        return self._snapshot().get("standings")

    # -- the challenge (10.7) -----------------------------------------------------------

    def challenge_state(self, token):
        if self.challenge is None:
            return {"type": "challenge", "active": False, "available": False}
        out = self.challenge.state(token)
        out["available"] = True
        return out

    def challenge_call(self, action, body):
        """(status, answer) of a challenge POST."""
        from ..broadcast.challenge import ChallengeError

        if self.challenge is None:
            return 404, {"type": "error", "code": "not_found"}
        try:
            if action == "start":
                token = self.challenge.start(str(body.get("player", "")), str(body.get("color", "")))
                return 200, {"type": "ok", "token": token}
            if action == "move":
                self.challenge.move(body.get("token"), str(body.get("uci", "")))
                return 200, {"type": "ok"}
            if action == "resign":
                self.challenge.resign(body.get("token"))
                return 200, {"type": "ok"}
        except ChallengeError as exc:
            status = {"busy": 409, "forbidden": 403}.get(exc.code, 400)
            return status, {"type": "error", "code": exc.code, "text": exc.text}
        return 404, {"type": "error", "code": "not_found"}

    def player(self, key):
        """The player screen (10.6): player items and games whose broadcast
        is over only."""
        snap = self._snapshot()
        if not snap:
            return None
        players = {p["key"]: p for p in snap.get("players") or []}
        if key not in players:
            return None
        ctx = snap["ctx"]
        done = list(snap.get("done") or ())
        return playerstats.summary(key, players, done, ctx.book, snap.get("standings"), self._game_stats)

    def _game_stats(self, gid, side):
        """Statistics of a game whose broadcast is over (cached: it never
        changes), read with a short read-only connection."""
        with self._stats_lock:
            if (gid, side) in self._stats:
                return self._stats[(gid, side)]
        try:
            record = statemod.read_record(self.db_path, self.source.run_id, gid)
        except Exception:  # noqa: BLE001 - an unreadable game has no statistics
            record = None
        out = {}
        if record is not None:
            for one in ("w", "b"):
                out[one] = playerstats.game_stats(record, one)
        with self._stats_lock:
            for one, stats in out.items():
                self._stats[(gid, one)] = stats
        return out.get(side)

    def players(self):
        return {"players": self._snapshot().get("players") or []}

    def games(self, round_index=None, player=None, kind=None):
        """The replay list: games whose broadcast is over (10.5), newest
        first, filtered by round, player and commentary kind."""
        items = list(self._snapshot().get("done") or ())
        if round_index not in (None, ""):
            try:
                wanted = int(round_index)
            except ValueError:
                wanted = -1
            items = [d for d in items if d["round"] == wanted]
        if player:
            items = [d for d in items if player in (d["white"], d["black"])]
        if kind:
            items = [d for d in items if kind in d["kinds"]]
        items.sort(key=lambda d: -d["number"])
        return {"games": [{k: v for k, v in d.items() if k != "number"} for d in items]}

    def test_truth(self):
        """Test hook only (--test-hooks, loopback): what is really shown and
        what is really computed. Never reachable otherwise."""
        return self.room.test_truth()

    def connect(self, remote):
        return {
            "addresses": self.addresses(),
            "phones": len(self.hub.phones),
            "viewers": self.hub.viewers(),
            "notes": [{"level": note[0], "text": note[1]} for note in self.notes],
            "this_pc": is_loopback(remote),
            "trademark": "QR Code는 DENSO WAVE의 등록 상표입니다",
        }

    def control(self, action, value):
        if action == "shutdown":
            self.on_shutdown()
            return
        self.room.command(action, value)

    def on_shutdown(self):  # replaced by the app
        pass

    def log_control(self, action, remote, allowed):
        key = self.source.key
        self.writer.submit(lambda store: statemod.log_control(store, key, action, remote, allowed))

    # -- snapshots for the hub ------------------------------------------------------------

    def snapshot_messages(self, channel, snapshot, client):
        snapshot = snapshot or {}
        if channel == "state":
            return [m for m in (snapshot.get("state"), snapshot.get("focus")) if m]
        if channel == "control":
            return [snapshot["control"]] if client.control and snapshot.get("control") else []
        if channel in ("round", "multi", "standings"):
            message = snapshot.get(channel)
            return [message] if message else []
        if channel == "notices":
            return [{"type": "notices", "items": list(snapshot.get("notices") or ())}]
        if channel.startswith("live:"):
            gid = channel[5:]
            view = (snapshot.get("games") or {}).get(gid)
            if view is None and gid in (snapshot.get("archive") or ()):
                try:
                    view = self.game(gid)
                except Exception:  # noqa: BLE001 - an unreadable game is "not found"
                    view = None
            if view is None:
                return [{"type": "error", "code": "not_found", "gid": gid}]
            return [view]
        return []


# -- start ------------------------------------------------------------------------------------


def should_exit_when_finished(args):
    """Whether the server stops by itself once the league is finished: only
    for runs without a person (--exit-when-done, or --exit-after-round whose
    round count the league did not reach). A normal server stays up so the
    replays and the standings can still be watched."""
    return bool(args.exit_when_done) or args.exit_after_round is not None


def default_db(args):
    name = "quick.sqlite" if args.quick else "exhibition.sqlite"
    return os.path.join(DEFAULT_DIR, name)


def healthy(port, nonce):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as response:
            return response.read().decode("ascii", "replace").strip() == f"ok {nonce}"
    except OSError:
        return False


def other_server(beat, args, console, claimed=False):
    """Another server holds the database: 0 when it answers (its page is
    opened), 1 when it is still starting, None when it is gone (a crash or
    a closed console window left a fresh beat: this server takes over)."""
    port = int(beat.get("port") or 0)
    if port and healthy(port, beat.get("nonce", "")):
        url = f"http://127.0.0.1:{port}/"
        console.say(f"a spectator server already runs on this database: {url}")
        if not args.no_open:
            open_browser(url, console)
        return 0
    if statemod.pid_alive(beat.get("pid")):
        console.say(f"another spectator server (process {beat.get('pid')}) is starting on this database; "
                    "try again in a few seconds")
        return 1
    if claimed:
        return None
    console.say("the last server on this database stopped without saying so; going on from its saved position")
    return None


def open_browser(url, console):
    def run():
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            console.say(f"could not open a browser; open {url} yourself")

    threading.Thread(target=run, name="cec-browser", daemon=True).start()


def main(argv=None, console=None):
    args = build_parser().parse_args(argv)
    own_console = console is None
    console = console or Console(tag=TAG)
    try:
        return run(args, console)
    except ConfigError as exc:
        console.say(f"error: {exc}")
        return 2
    finally:
        if own_console:
            console.close()


def run(args, console):
    config = Config.load(args.config)
    screen = ScreenSettings.load(args.config)
    db_path = os.path.abspath(args.db or default_db(args))
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    if args.jobs is not None and args.jobs < 1:
        raise ConfigError("--jobs must be at least 1")
    if not os.path.isfile(config.engine_path):
        raise ConfigError(f"engine binary not found: {config.engine_path} (build it: scripts/setup)")

    other = statemod.running_instance(db_path)
    if other is not None:
        code = other_server(other, args, console)
        if code is not None:
            return code

    variant = "quick" if args.quick else ("div1" if args.divisions == 1 else "full")
    build = engine_build_info(config.engine_path, config.root)
    writer = Writer(db_path, upgrade=True, on_error=lambda text: console.say("writer error: " + text.strip().splitlines()[-1]))
    writer.start()
    shutdown_done = threading.Event()
    nonce = secrets.token_hex(8)
    try:
        # One server per database (4.5): claimed in one write transaction
        # before anything else is written, so two starts cannot both pass.
        other = writer.run(lambda store: statemod.claim_instance(store, os.getpid(), nonce))
        if other is not None:
            code = other_server(other, args, console, claimed=True)
            return 1 if code is None else code
        source, warnings = exhibition.open_league(
            writer, config, build, variant, new=args.new, divisions=args.divisions, base_budget=args.base_budget
        )
        league_config = source.config
        jobs = args.jobs or league_config.concurrency
        pool = JobPool(jobs, league_config, build, low_priority=True)
        scheduler = Scheduler(pool, extra_fields={"record_lines": True})
        notes = windiag.path_notes(db_path)
        api_holder = {}
        hub = Hub(
            lambda channel, snapshot, client: api_holder["api"].snapshot_messages(channel, snapshot, client),
            send_delay_ms=args.test_send_delay_ms if args.test_hooks else 0,
        )
        room = Room(
            source, scheduler, writer, hub, screen, mode=args.mode or "watch", speed=args.speed,
            assume_viewer=args.assume_viewer, jobs=jobs, log=console.say, warnings=warnings,
        )
        pool.on_done = room.wake
        hub.on_viewers = room.wake
        room.restore()
        if args.mode:
            room.mode = args.mode
        api = Api(room, hub, writer, source, db_path, screen, notes)
        api.nonce = nonce
        api_holder["api"] = api
        challenge = ChallengeManager(writer, source, league_config, room.players_public, log=console.say)
        try:
            challenge.restore()
        except Exception as exc:  # noqa: BLE001 - the broadcast does not need the challenge
            console.say(f"could not resume the challenge: {exc}")
        api.challenge = challenge
        security = Security(netinfo.LocalAddresses(), screen.password, screen.get("public_host"))
        host = args.host or screen["host"]
        first_port = args.port or int(screen["port"])
        server = None
        port = None
        ports = list(range(first_port, first_port + PORT_TRIES))
        while ports:
            server, port = bind_server(host, ports, api, security, hub, args.test_hooks)
            api.port = port
            threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="cec-http",
                             daemon=True).start()
            if host not in ("0.0.0.0", "127.0.0.1", "", "localhost") or healthy(port, api.nonce):
                break
            console.say(f"port {port} answers for another program; trying the next one")
            server.shutdown()
            server.server_close()
            ports = [p for p in ports if p > port]
            server = None
        if server is None:
            raise ConfigError("no usable port")

        stop = threading.Event()

        def beat():
            while not stop.wait(1.0):
                writer.submit(lambda store: statemod.write_beat(store, os.getpid(), port, nonce))

        writer.submit(lambda store: statemod.write_beat(store, os.getpid(), port, nonce))
        threading.Thread(target=beat, name="cec-beat", daemon=True).start()
        room.start_thread()
        hub.start_ticker()

        requested = threading.Event()

        def shutdown():
            # Runs once, on the main thread (the stop button only asks).
            if shutdown_done.is_set():
                return
            shutdown_done.set()
            console.say("stopping: saving the broadcast position")
            stop.set()
            scheduler.close(cancel=True, wait=False)
            challenge.close()
            room.stop()
            try:
                writer.flush(timeout=30)
            except Exception:  # noqa: BLE001
                pass
            hub.close_all()
            server.shutdown()
            server.server_close()
            writer.submit(lambda store: statemod.clear_beat(store, nonce))

        api.on_shutdown = requested.set
        banner(console, source, room, db_path, port, api, jobs, host)
        if args.autostart:
            room.command("start")  # after the banner, so the terminal reads in order
        if os.name == "nt":

            def diagnose():
                found = windiag.network_notes()
                api.notes.extend(found)
                for _level, _ko, english in found:
                    console.say(f"network: {english}")

            threading.Thread(target=diagnose, name="cec-windiag", daemon=True).start()
        if not args.no_open:
            open_browser(f"http://127.0.0.1:{port}/", console)

        keep = windiag.KeepAwake()
        code = 0
        try:
            while not requested.is_set():
                time.sleep(0.25)
                # The room's last published state (read, never computed here).
                published = room.published_state()
                keep.set(published.get("clock") == "running" and published.get("viewers", 0) > 0)
                if args.exit_after_round is not None and room.rounds_completed >= args.exit_after_round:
                    console.say(f"{room.rounds_completed} round(s) broadcast; stopping (--exit-after-round)")
                    break
                if room.finished and should_exit_when_finished(args):
                    console.say("the league is finished; stopping (--exit-when-done)"
                                if args.exit_when_done else "the league is finished; stopping")
                    break
        except KeyboardInterrupt:
            console.say("Ctrl+C")
            code = 130
        finally:
            keep.set(False)
            shutdown()
        return code
    finally:
        writer.close()


def banner(console, source, room, db_path, port, api, jobs, host):
    info = source.describe()
    competition = info.competitions[0]
    players = sum(d.size for d in competition.divisions)
    console.say(
        f"exhibition league {source.name}: {players} players, {len(competition.divisions)} division(s), "
        f"{competition.rounds} rounds, B {source.base_budget}, {jobs} game(s) at a time"
    )
    console.say(f"database {db_path}")
    console.say(f"this PC:             http://127.0.0.1:{port}/")
    addresses = api.addresses() if host not in ("127.0.0.1", "localhost") else []
    if addresses:
        lines = qr_lines(addresses[0], console.stream)
        console.say(f"phones on the Wi-Fi: {addresses[0]}" + ("   (QR code below)" if lines else ""))
        for extra in addresses[1:]:
            console.say(f"                     {extra}")
        for line in lines:
            console.raw("        " + line)
    else:
        console.say("listening on this PC only (--host 127.0.0.1)")
    if room.warnings:
        console.say("note: the settings differ from the league's copy; the league keeps its copy "
                    "(details on the control screen)")
    for note in api.notes:
        console.say("note: " + note[2])
    console.say("Ctrl+C, or the stop button on the control screen, stops the server; the broadcast "
                "position is saved.")
