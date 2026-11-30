"""The HTTP server: routes, static files, Host/Origin checks, control rights,
the WebSocket loop and polling (docs/m5-spectator.md 9).

Nothing here reads a table: the answers come from the app's `api` object,
which takes them from broadcast/views.py.
"""

import hashlib
import hmac
import http.server
import ipaddress
import json
import os
import secrets
import socket
import threading
import time
import urllib.parse

from . import websocket as ws
from .hub import channel_ok as hub_channel_ok
from .hub import is_loopback

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# Fixed MIME types (Windows' mimetypes reads the registry and may say
# text/plain for .js, which browsers refuse for modules).
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".json": "application/json; charset=utf-8",
}
MAX_BODY = 16 * 1024
REQUEST_TIMEOUT_S = 30.0
WS_TIMEOUT_S = 60.0
LOGIN_LIMIT = 5
LOGIN_BLOCK_S = 30.0
LOG_EVERY_S = 10.0
DRAIN_BYTES = 1024 * 1024
DRAIN_S = 2.0
NOT_FOUND = {"error": "not_found"}
CONTROL_ACTIONS = ("start", "pause", "resume", "skip_round", "skip_competition", "mode", "retry", "shutdown")


def static_files():
    """{name: (bytes, etag, mime)} of the static folder (no subfolders)."""
    out = {}
    for name in sorted(os.listdir(STATIC_DIR)):
        path = os.path.join(STATIC_DIR, name)
        ext = os.path.splitext(name)[1].lower()
        if not os.path.isfile(path) or ext not in MIME:
            continue
        with open(path, "rb") as handle:
            data = handle.read()
        out[name] = (data, '"' + hashlib.sha256(data).hexdigest()[:20] + '"', MIME[ext])
    return out


def bad_path(raw):
    lowered = raw.lower()
    return ".." in raw or "\\" in raw or ":" in raw or "%2f" in lowered or "%5c" in lowered or "%2e" in lowered


def host_name(value):
    """The Host header without the port (IPv6 brackets removed)."""
    value = (value or "").strip()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else ""
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_ip(text):
    try:
        ipaddress.ip_address(text)
        return True
    except ValueError:
        return False


class Security:
    """Who may control, which Host names are served, the password."""

    def __init__(self, local_addresses, password="", public_host="", hostname=None):
        self.local = local_addresses
        self.password = password or ""
        self.public_host = (public_host or "").strip().lower()
        self.hostname = (hostname or socket.gethostname()).lower()
        self.tokens = set()
        self.failures = {}
        self.lock = threading.Lock()
        self._logged = {}

    def host_ok(self, host_header):
        name = host_name(host_header).lower()
        if not name:
            return False
        if is_ip(name):
            return True
        allowed = {"localhost", self.hostname, self.hostname + ".local"}
        if self.public_host:
            allowed.add(self.public_host)
        return name in allowed

    def origin_ok(self, origin, host_header):
        return bool(origin) and origin == "http://" + (host_header or "").strip()

    def can_control(self, remote):
        return self.local.is_local(remote)

    def token_ok(self, token):
        if not token:
            return False
        with self.lock:
            return any(hmac.compare_digest(str(token), known) for known in self.tokens)

    def login(self, remote, password):
        """A token, or None (wrong password, no password set, or blocked
        for 30 s after 5 wrong ones from one address)."""
        now = time.monotonic()
        with self.lock:
            count, last = self.failures.get(remote, (0, 0.0))
            if count >= LOGIN_LIMIT:
                if now - last < LOGIN_BLOCK_S:
                    return None
                count = 0
            if not self.password or not hmac.compare_digest(
                str(password).encode("utf-8"), self.password.encode("utf-8")
            ):
                self.failures[remote] = (count + 1, now)
                return None
            self.failures.pop(remote, None)
            token = secrets.token_urlsafe(16)
            self.tokens.add(token)
            return token

    def should_log(self, remote, allowed):
        """Allowed attempts are always logged; refused ones once per
        address every 10 s."""
        if allowed:
            return True
        now = time.monotonic()
        with self.lock:
            last = self._logged.get(remote)
            if last is not None and now - last < LOG_EVERY_S:
                return False
            self._logged[remote] = now
            return True


class _Viewer:
    """A polling screen as the snapshot functions see a client."""

    def __init__(self, control):
        self.control = control


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, api, security, hub, test_hooks=False):
        if os.name == "nt":
            # Windows' SO_REUSEADDR lets another process take the same port;
            # SO_EXCLUSIVEADDRUSE makes a second server move to the next one.
            self.allow_reuse_address = False
        self.api = api
        self.security = security
        self.hub = hub
        self.test_hooks = test_hooks
        self.static = static_files()
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        # A broken connection or a malformed request is the client's
        # business; tracebacks on the terminal would push the QR code away
        # (and a blocked Windows console would block this thread).
        self.errors = getattr(self, "errors", 0) + 1

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def bind_server(host, ports, api, security, hub, test_hooks=False):
    """The first port of `ports` that can be bound: (server, port)."""
    last = None
    for port in ports:
        try:
            server = Server((host, port), api, security, hub, test_hooks)
            return server, server.server_address[1]
        except OSError as exc:
            last = exc
    raise OSError(f"no free port among {ports[0]}..{ports[-1]}: {last}")


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = REQUEST_TIMEOUT_S
    server_version = "cec-watch"
    sys_version = ""

    def log_message(self, fmt, *args):  # noqa: D401 - quiet: the QR must stay on screen
        pass

    # -- helpers ---------------------------------------------------------------------

    @property
    def remote(self):
        return self.client_address[0]

    @property
    def local_address(self):
        try:
            return self.connection.getsockname()[0]
        except OSError:
            return None

    def _send(self, status, body, ctype="application/json; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def _raw_json(self, status, text):
        self._send(status, text.encode("utf-8"))

    def _not_found(self):
        self._json(404, NOT_FOUND)

    def _checked(self):
        if not self.server.security.host_ok(self.headers.get("Host")):
            self._send(421, b"misdirected request", "text/plain; charset=utf-8")
            return False
        return True

    def _can_control(self, token=None):
        security = self.server.security
        return security.can_control(self.remote) or security.token_ok(token)

    # -- GET ------------------------------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._checked():
            return
        raw_path, _, query = self.path.partition("?")
        if bad_path(raw_path):
            self._not_found()
            return
        params = {k: v[-1] for k, v in urllib.parse.parse_qs(query).items()}
        api = self.server.api
        if raw_path == "/ws":
            self._websocket()
            return
        if raw_path in ("/", "/index.html"):
            self._static("index.html")
            return
        if raw_path.startswith("/static/"):
            self._static(raw_path[len("/static/"):])
            return
        if raw_path == "/healthz":
            self._send(200, f"ok {api.nonce}".encode("ascii"), "text/plain; charset=utf-8")
            return
        if raw_path == "/api/state":
            self._json(200, api.state(self._can_control(params.get("token")), self.remote))
            return
        if raw_path == "/api/control-state":
            if not self._can_control(params.get("token")):
                self._json(403, {"error": "forbidden"})
                return
            self._json(200, api.control_state())
            return
        if raw_path == "/api/round":
            try:
                index = int(params.get("index", "0"))
            except ValueError:
                index = -1
            out = api.round(index)
            self._json(200, out) if out is not None else self._not_found()
            return
        if raw_path == "/api/game":
            out = api.game(params.get("gid", ""))
            self._json(200, out) if out is not None else self._not_found()
            return
        if raw_path == "/api/standings":
            out = api.standings()
            self._json(200, out) if out is not None else self._not_found()
            return
        if raw_path == "/api/players":
            self._json(200, api.players())
            return
        if raw_path == "/api/challenge":
            self._json(200, api.challenge_state(params.get("token")))
            return
        if raw_path == "/api/player":
            out = api.player(params.get("key", ""))
            self._json(200, out) if out is not None else self._not_found()
            return
        if raw_path == "/api/games":
            self._json(200, api.games(params.get("round"), params.get("player"), params.get("kind")))
            return
        if raw_path == "/api/test/truth":
            # Test hook (--test-hooks, loopback only): the true broadcast
            # position and every computed game, for the spoiler checks.
            if not (self.server.test_hooks and is_loopback(self.remote)):
                self._not_found()
                return
            self._json(200, api.test_truth())
            return
        if raw_path == "/api/connect":
            self._json(200, api.connect(self.remote))
            return
        if raw_path == "/api/qr.svg":
            try:
                index = int(params.get("addr", "0"))
            except ValueError:
                index = -1
            svg = api.qr_svg(index)
            if svg is None:
                self._not_found()
            else:
                self._send(200, svg.encode("ascii"), MIME[".svg"])
            return
        if raw_path == "/api/poll":
            self._poll(params)
            return
        if raw_path == "/api/snapshot":
            self._snapshot(params)
            return
        self._not_found()

    def _snapshot(self, params):
        """A channel's snapshot for a polling screen: the same messages a
        WebSocket screen gets when it subscribes, with the channel's cseq
        (so the ring's older messages are dropped) and the server's epoch."""
        channel = params.get("ch", "")
        hub = self.server.hub
        if not hub_channel_ok(channel):
            self._json(400, {"error": "bad_channel"})
            return
        viewer = _Viewer(self._can_control(params.get("token")))
        if channel == "control" and not viewer.control:
            self._json(403, {"error": "forbidden"})
            return
        snapshot, cseqs, seq = hub.snapshot_with_seq()
        cseq = cseqs.get(channel, 0)
        messages = []
        for message in self.server.api.snapshot_messages(channel, snapshot, viewer) or [{"type": "empty"}]:
            out = dict(message)
            out.update({"ch": channel, "cseq": cseq, "snapshot": True})
            messages.append(out)
        self._json(200, {"seq": seq, "epoch": self.server.api.nonce, "messages": messages})

    def _static(self, name):
        entry = self.server.static.get(name)
        if entry is None or "/" in name:
            self._not_found()
            return
        data, etag, mime = entry
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send(200, data, mime, {"ETag": etag})

    def _poll(self, params):
        try:
            since = int(params.get("since", "0"))
        except ValueError:
            since = 0
        channels = [c for c in params.get("channels", "").split(",") if c]
        visible = params.get("visible", "1") == "1"
        out = self.server.hub.poll(since, channels, params.get("cid"), visible, self.remote, self.local_address)
        epoch = json.dumps(str(self.server.api.nonce))
        if out.get("resync"):
            self._raw_json(200, '{"seq":%d,"epoch":%s,"messages":[],"resync":true}' % (out["seq"], epoch))
            return
        self._raw_json(200, '{"seq":%d,"epoch":%s,"messages":[%s]}' % (out["seq"], epoch, ",".join(out["raw"])))

    # -- POST -----------------------------------------------------------------------------

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY:
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def do_POST(self):
        if not self._checked():
            return
        if not self.server.security.origin_ok(self.headers.get("Origin"), self.headers.get("Host")):
            self._json(403, {"error": "origin"})
            return
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._json(415, {"error": "json_only"})
            return
        body = self._body()
        if body is None:
            self._json(400, {"error": "bad_request"})
            return
        path = self.path.partition("?")[0]
        api = self.server.api
        if path == "/api/login":
            token = self.server.security.login(self.remote, body.get("password", ""))
            if self.server.security.should_log(self.remote, token is not None):
                api.log_control("login", self.remote, token is not None)
            if token is None:
                self._json(403, {"error": "login"})
            else:
                self._json(200, {"type": "login_ok", "token": token})
            return
        if path == "/api/control":
            status, out = self.control(body.get("action"), body.get("value"), body.get("token"), self.remote)
            self._json(status, out)
            return
        if path.startswith("/api/challenge/"):
            # The challenge needs no control rights (spec: a phone can play);
            # its token decides who moves.
            status, out = api.challenge_call(path[len("/api/challenge/"):], body)
            self._json(status, out)
            return
        if path == "/api/shutdown":
            status, out = self.control("shutdown", None, None, self.remote)
            self._json(status, out)
            return
        self._not_found()

    def control(self, action, value, token, remote):
        """Checks the right to control and passes the action on."""
        api = self.server.api
        security = self.server.security
        if action not in CONTROL_ACTIONS:
            return 400, {"type": "error", "code": "bad_action", "text": "알 수 없는 동작입니다"}
        if action == "shutdown":
            allowed = is_loopback(remote)
        else:
            allowed = security.can_control(remote) or security.token_ok(token)
        if security.should_log(remote, allowed):
            api.log_control(action, remote, allowed)
        if not allowed:
            return 403, {"type": "error", "code": "forbidden", "text": "이 화면은 보기 전용입니다"}
        api.control(action, value)
        return 200, {"type": "ok", "action": action}

    # -- WebSocket ------------------------------------------------------------------------

    def _websocket(self):
        self.close_connection = True
        security = self.server.security
        status, extra, key = ws.check_handshake(self.headers)
        if status != 101:
            self._send(status, b"websocket handshake refused", "text/plain; charset=utf-8", extra)
            return
        if not security.origin_ok(self.headers.get("Origin"), self.headers.get("Host")):
            self._send(403, b"origin refused", "text/plain; charset=utf-8")
            return
        hub = self.server.hub
        if hub.ws_count() >= 32:
            self._send(503, b"too many screens", "text/plain; charset=utf-8")
            return
        self.wfile.write(ws.handshake_response(key))
        self.wfile.flush()
        client = hub.add_client(self.connection, self.remote, self.local_address, security.can_control(self.remote))
        if client is None:
            return
        api = self.server.api
        try:
            self.connection.settimeout(WS_TIMEOUT_S)
            client.send_json(api.hello(client.control, self.remote))
            hub.subscribe(client, ["state"])
            reader = ws.FrameReader(self.rfile)

            def on_control(opcode, payload):
                hub.heard(client)
                if opcode == ws.OP_PING:
                    client.enqueue(ws.pong_frame(payload), force=True)

            while True:
                message = reader.read_message(on_control)
                hub.heard(client)
                if message[0] == "close":
                    client.enqueue(ws.close_reply(message[1]), force=True)
                    break
                self._ws_message(client, message[1])
        except ws.ProtocolError as exc:
            client.enqueue(ws.close_frame(exc.code), force=True)
            self._drain()
        except (ws.ConnectionClosed, socket.timeout, OSError):
            pass
        finally:
            with client.cond:
                client.closing = True
                client.cond.notify()
            hub.remove_client(client)
            if client.thread is not None:
                client.thread.join(2.0)

    def _drain(self, limit=DRAIN_BYTES, seconds=DRAIN_S):
        """After a protocol error: read and drop what the screen still sends
        (an oversized frame's payload) for a moment, so the close frame
        reaches it instead of a TCP reset (unread data at close)."""
        deadline = time.monotonic() + seconds
        try:
            self.connection.settimeout(0.25)
            read = 0
            while read < limit and time.monotonic() < deadline:
                try:
                    chunk = self.connection.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                read += len(chunk)
        except OSError:
            pass

    def _ws_message(self, client, text):
        try:
            self._ws_dispatch(client, text)
        except (TypeError, ValueError, AttributeError, KeyError):
            # A malformed message ({"channels": 5}) is answered, never a
            # dropped connection.
            client.send_json({"type": "error", "code": "bad_request", "text": "잘못된 메시지입니다"})

    def _ws_dispatch(self, client, text):
        hub = self.server.hub
        api = self.server.api
        try:
            data = json.loads(text)
        except ValueError:
            client.send_json({"type": "error", "code": "bad_json", "text": "잘못된 메시지입니다"})
            return
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if kind in ("sub", "unsub"):
            channels = data.get("channels") or []
            if not isinstance(channels, list):
                raise TypeError("channels must be a list")
            channels = [str(c) for c in channels][:16]
            token = data.get("token")
            if token and self.server.security.token_ok(token):
                client.token = token  # a phone that logged in (password)
            if kind == "sub":
                hub.subscribe(client, channels)
            else:
                hub.unsubscribe(client, channels)
        elif kind == "visible":
            hub.set_visible(client, bool(data.get("visible")))
        elif kind == "ping":
            client.send_json({"type": "pong", "t": round(time.time() * 1000)})
        elif kind == "login":
            token = self.server.security.login(client.remote, data.get("password", ""))
            if self.server.security.should_log(client.remote, token is not None):
                api.log_control("login", client.remote, token is not None)
            if token is None:
                client.send_json({"type": "error", "code": "login", "text": "비밀번호가 맞지 않습니다"})
            else:
                client.token = token
                client.send_json({"type": "login_ok", "token": token})
        elif kind == "control":
            token = data.get("token")
            if token and self.server.security.token_ok(token):
                client.token = token
            status, out = self.control(data.get("action"), data.get("value"), token, client.remote)
            if status != 200:
                client.send_json(out)
        else:
            client.send_json({"type": "error", "code": "bad_type", "text": "알 수 없는 메시지입니다"})
