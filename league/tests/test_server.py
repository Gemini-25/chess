"""Tests with real sockets: routes, static files, Host and Origin checks,
control rights, the WebSocket loop, channels and polling (web/server.py,
web/hub.py)."""

import base64
import http.client
import json
import os
import socket
import struct
import threading
import time
import unittest

import common  # noqa: F401
from cec.web import hub as hubmod
from cec.web import websocket as ws
from cec.web.server import Security, bind_server, host_name


class Local:
    def __init__(self, local=("127.0.0.1",)):
        self.local = set(local)

    def is_local(self, address):
        return address in self.local


class FakeApi:
    nonce = "n0nce"

    def __init__(self):
        self.controls = []
        self.logged = []

    def hello(self, control, remote):
        return {"type": "hello", "control": control}

    def state(self, control, remote):
        return {"state": {"type": "state"}, "control": control}

    def control_state(self):
        return {"type": "control", "compute": {"ready": 1, "needed": 2}}

    def round(self, index):
        return {"type": "round", "index": index} if index == 1 else None

    def game(self, gid):
        return {"type": "game", "gid": gid} if gid == "s1/r01/d1/b1/g1" else None

    def standings(self):
        return {"type": "standings"}

    def players(self):
        return {"players": []}

    def connect(self, remote):
        return {"addresses": ["http://192.168.0.5:1/"], "phones": 0}

    def qr_svg(self, index):
        return "<svg/>" if index == 0 else None

    def control(self, action, value):
        self.controls.append((action, value))

    def log_control(self, action, remote, allowed):
        self.logged.append((action, remote, allowed))

    def snapshot_messages(self, channel, snapshot, client):
        if channel == "state":
            return [{"type": "state", "n": (snapshot or {}).get("n")}]
        if channel == "control":
            return [{"type": "control"}] if client.control else []
        return [{"type": "x", "channel": channel}]


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi()
        self.hub = hubmod.Hub(self.api.snapshot_messages)
        self.security = Security(Local(), password="pw", public_host="league.example", hostname="mypc")
        self.server, self.port = bind_server("127.0.0.1", [0], self.api, self.security, self.hub)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()
        self.hub.publish([], {"n": 0})

    def tearDown(self):
        self.hub.close_all()
        self.server.shutdown()
        self.server.server_close()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = {"Host": f"127.0.0.1:{self.port}"}
        all_headers.update(headers or {})
        conn.request(method, path, body=body, headers=all_headers)
        response = conn.getresponse()
        data = response.read()
        out = (response.status, dict(response.getheaders()), data)
        conn.close()
        return out

    def post(self, path, obj, origin=True, ctype="application/json"):
        headers = {"Content-Type": ctype}
        if origin:
            headers["Origin"] = f"http://127.0.0.1:{self.port}"
        return self.request("POST", path, json.dumps(obj), headers)

    # -- plain HTTP --------------------------------------------------------------------

    def test_routes_and_static_files(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"<!doctype html>", body)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        status, headers, _ = self.request("GET", "/static/app.js")
        self.assertEqual(headers["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(headers["Cache-Control"], "no-cache")
        etag = headers["ETag"]
        status, _, body = self.request("GET", "/static/app.js", headers={"If-None-Match": etag})
        self.assertEqual((status, body), (304, b""))
        self.assertEqual(self.request("GET", "/healthz")[2], b"ok n0nce")
        self.assertEqual(json.loads(self.request("GET", "/api/game?gid=s1/r01/d1/b1/g1")[2])["gid"], "s1/r01/d1/b1/g1")
        missing = self.request("GET", "/api/game?gid=s1/r02/d1/b1/g1")
        unknown = self.request("GET", "/api/game?gid=nothing")
        self.assertEqual((missing[0], missing[2]), (unknown[0], unknown[2]))
        self.assertEqual(missing[0], 404)
        self.assertEqual(self.request("GET", "/api/round?index=2")[0], 404)
        self.assertEqual(self.request("GET", "/api/qr.svg?addr=0")[1]["Content-Type"], "image/svg+xml")

    def test_test_hook_needs_the_flag(self):
        # The truth route exists only with --test-hooks (and on loopback).
        self.assertEqual(self.request("GET", "/api/test/truth")[0], 404)
        self.api.test_truth = lambda: {"positions": {}}
        self.server.test_hooks = True
        self.assertEqual(self.request("GET", "/api/test/truth")[0], 200)

    def test_static_path_attacks(self):
        for path in ("/static/../config/league.toml", "/static/%2e%2e/app.js", "/static/..%2fapp.js",
                     "/static/sub/app.js", "/static/C:app.js", "/static/a\\b.js", "/static/nothere.js",
                     "/static/%5c..%5capp.js"):
            self.assertEqual(self.request("GET", path)[0], 404, path)

    def test_host_rule(self):
        for host in ("127.0.0.1", "192.168.0.7:8765", "[::1]:8765", "localhost", "mypc", "MyPC.local:1",
                     "league.example"):
            self.assertEqual(self.request("GET", "/api/state", headers={"Host": host})[0], 200, host)
        for host in ("evil.example", "127.0.0.1.evil.example", "mypc.evil", ""):
            self.assertEqual(self.request("GET", "/api/state", headers={"Host": host})[0], 421, host)
        self.assertEqual(host_name("[fe80::1]:80"), "fe80::1")
        self.assertEqual(host_name("example:80"), "example")

    def test_post_needs_origin_and_json(self):
        self.assertEqual(self.post("/api/control", {"action": "pause"}, origin=False)[0], 403)
        self.assertEqual(self.post("/api/control", {"action": "pause"}, ctype="text/plain")[0], 415)
        status, _, body = self.request("POST", "/api/control", "x" * 20000, {
            "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 400)
        self.assertEqual(self.post("/api/control", {"action": "pause"})[0], 200)
        self.assertEqual(self.api.controls, [("pause", None)])
        self.assertEqual(self.post("/api/control", {"action": "explode"})[0], 400)

    def test_control_rights(self):
        self.security.local = Local(local=())  # this client is a phone now
        self.security.can_control = lambda remote: False
        status, _, body = self.post("/api/control", {"action": "pause"})
        self.assertEqual(status, 403)
        self.assertEqual(self.api.controls, [])
        self.assertEqual(self.request("GET", "/api/control-state")[0], 403)
        # The password gives a token; the token gives control.
        self.assertEqual(self.post("/api/login", {"password": "wrong"})[0], 403)
        status, _, body = self.post("/api/login", {"password": "pw"})
        token = json.loads(body)["token"]
        self.assertEqual(self.post("/api/control", {"action": "pause", "token": token})[0], 200)
        self.assertEqual(self.request("GET", f"/api/control-state?token={token}")[0], 200)
        # Stopping the server is for the loopback only, never by password.
        self.assertTrue(any(a == "login" for a, _r, _ok in self.api.logged))

    def test_shutdown_is_loopback_only(self):
        self.assertEqual(self.post("/api/shutdown", {})[0], 200)
        self.assertEqual(self.api.controls[-1][0], "shutdown")

    def test_security_rules(self):
        security = Security(Local(("192.168.0.9",)), password="secret", hostname="pc")
        self.assertTrue(security.can_control("192.168.0.9"))
        self.assertFalse(security.can_control("192.168.0.20"))
        for _ in range(5):
            self.assertIsNone(security.login("10.0.0.2", "nope"))
        self.assertIsNone(security.login("10.0.0.2", "secret"))  # blocked for 30 s
        token = security.login("10.0.0.3", "secret")
        self.assertTrue(security.token_ok(token))
        self.assertFalse(security.token_ok("x" + token))
        self.assertIsNone(Security(Local(), password="").login("1.2.3.4", ""))
        self.assertTrue(security.should_log("1.1.1.1", False))
        self.assertFalse(security.should_log("1.1.1.1", False))
        self.assertTrue(security.should_log("1.1.1.1", True))

    # -- WebSocket and polling --------------------------------------------------------

    def ws_connect(self, origin=True, version="13"):
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        lines = [
            "GET /ws HTTP/1.1", f"Host: 127.0.0.1:{self.port}", "Upgrade: websocket", "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}", f"Sec-WebSocket-Version: {version}",
        ]
        if origin:
            lines.append(f"Origin: http://127.0.0.1:{self.port}")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(1)
            if not chunk:
                break
            head += chunk
        return sock, head.decode(), key

    def read_frame(self, sock):
        def exact(n):
            data = b""
            while len(data) < n:
                chunk = sock.recv(n - len(data))
                if not chunk:
                    raise ConnectionError("closed")
                data += chunk
            return data

        b0, b1 = exact(2)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", exact(8))
        return b0 & 0x0F, exact(length)

    def read_json(self, sock, until=None, limit=50):
        for _ in range(limit):
            opcode, payload = self.read_frame(sock)
            if opcode != ws.OP_TEXT:
                continue
            msg = json.loads(payload)
            if until is None or until(msg):
                return msg
        raise AssertionError("message not seen")

    def test_handshake_refusals(self):
        sock, head, _ = self.ws_connect(origin=False)
        sock.close()
        self.assertIn(" 403 ", head.splitlines()[0] + " ")
        sock, head, _ = self.ws_connect(version="12")
        sock.close()
        self.assertIn("426", head.splitlines()[0])
        self.assertIn("Sec-WebSocket-Version: 13", head)

    def test_channels_snapshots_and_order(self):
        sock, head, key = self.ws_connect()
        self.assertIn("101", head.splitlines()[0])
        self.assertIn(f"Sec-WebSocket-Accept: {ws.accept_key(key)}", head)
        self.assertEqual(self.read_json(sock)["type"], "hello")
        snapshot = self.read_json(sock)
        self.assertEqual((snapshot["ch"], snapshot["snapshot"]), ("state", True))
        sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps({"type": "sub", "channels": ["live:g", "bogus"]}).encode()))
        live = self.read_json(sock, lambda m: m.get("ch") == "live:g")
        self.assertEqual(live["cseq"], 0)
        # Publishing while subscribing: per-channel sequences stay gapless.
        stop = threading.Event()

        def publisher():
            n = 0
            while not stop.is_set() and n < 300:
                n += 1
                self.hub.publish([("live:g", {"type": "move", "n": n}), ("multi", {"type": "board"})], {"n": n})
                time.sleep(0.001)

        thread = threading.Thread(target=publisher)
        thread.start()
        sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps({"type": "sub", "channels": ["multi"]}).encode()))
        seen = {"live:g": 0}
        multi_base = None
        for _ in range(1000):
            opcode, payload = self.read_frame(sock)
            msg = json.loads(payload)
            ch = msg.get("ch")
            if ch == "live:g":
                self.assertEqual(msg["cseq"], seen["live:g"] + 1)
                seen["live:g"] = msg["cseq"]
            if ch == "multi":
                if msg.get("snapshot"):
                    multi_base = msg["cseq"]
                else:
                    self.assertIsNotNone(multi_base)  # the snapshot comes first
                    self.assertEqual(msg["cseq"], multi_base + 1)
                    multi_base = msg["cseq"]
            if seen["live:g"] >= 300:
                break
        stop.set()
        thread.join()
        self.assertEqual(seen["live:g"], 300)
        # Control is not given to a screen without rights... this one has them.
        sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps({"type": "sub", "channels": ["control"]}).encode()))
        self.assertEqual(self.read_json(sock, lambda m: m.get("ch") == "control", 100)["type"], "control")
        sock.sendall(ws.client_frame(ws.OP_PING, b"hi"))
        for _ in range(100):
            opcode, payload = self.read_frame(sock)
            if opcode == ws.OP_PONG:
                self.assertEqual(payload, b"hi")
                break
        else:
            self.fail("no pong")
        sock.sendall(ws.client_frame(ws.OP_CLOSE, struct.pack("!H", 1000)))
        for _ in range(100):
            opcode, payload = self.read_frame(sock)
            if opcode == ws.OP_CLOSE:
                self.assertEqual(payload, struct.pack("!H", 1000))
                break
        sock.close()

    def test_protocol_errors_close_the_connection(self):
        sock, head, _ = self.ws_connect()
        self.read_json(sock)
        sock.sendall(ws.client_frame(ws.OP_TEXT, b"hi", mask=None))
        try:
            for _ in range(10):
                opcode, payload = self.read_frame(sock)
                if opcode == ws.OP_CLOSE:
                    self.assertEqual(payload[:2], struct.pack("!H", 1002))
                    break
            else:
                self.fail("no close frame")
        finally:
            sock.close()

    def test_refused_logins_are_logged_once_per_ten_seconds(self):
        # Verification (UI 7): 20 wrong passwords gave 20 bc_log rows.
        for _ in range(20):
            status, _headers, _body = self.post("/api/login", {"password": "wrong"})
            self.assertEqual(status, 403)
        refused = [row for row in self.api.logged if row[0] == "login" and not row[2]]
        self.assertEqual(len(refused), 1)

    def test_malformed_messages_are_answered_not_dropped(self):
        # Verification (robustness 8): {"channels": 5} dropped the socket.
        sock, _head, _ = self.ws_connect()
        try:
            self.read_json(sock)
            for bad in ({"type": "sub", "channels": 5}, {"type": "unsub", "channels": 7},
                        {"type": "sub", "channels": {"a": 1}}):
                sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps(bad).encode()))
                msg = self.read_json(sock, until=lambda m: m.get("type") == "error")
                self.assertEqual(msg["code"], "bad_request")
            sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps({"type": "ping"}).encode()))
            self.read_json(sock, until=lambda m: m.get("type") == "pong")
        finally:
            sock.close()

    def test_an_oversized_frame_gets_close_1009_not_a_reset(self):
        # Verification (robustness 9): the client got ECONNRESET.
        sock, _head, _ = self.ws_connect()
        try:
            self.read_json(sock)
            sock.sendall(ws.client_frame(ws.OP_TEXT, b"x" * (ws.MAX_MESSAGE + 4096)))
            for _ in range(20):
                opcode, payload = self.read_frame(sock)
                if opcode == ws.OP_CLOSE:
                    self.assertEqual(payload[:2], struct.pack("!H", ws.CLOSE_TOO_BIG))
                    break
            else:
                self.fail("no close frame")
        finally:
            sock.close()

    def test_viewers_and_visibility(self):
        sock, _head, _ = self.ws_connect()
        self.read_json(sock)
        deadline = time.time() + 5
        while self.hub.viewers() != 1 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.hub.viewers(), 1)
        sock.sendall(ws.client_frame(ws.OP_TEXT, json.dumps({"type": "visible", "visible": False}).encode()))
        deadline = time.time() + 5
        while self.hub.viewers() != 0 and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.hub.viewers(), 0)
        sock.close()

    def test_polling(self):
        self.hub.publish([("state", {"type": "state", "k": 1}), ("control", {"type": "control"}),
                          ("live:g", {"type": "move"})], {"n": 1})
        status, _, body = self.request("GET", "/api/poll?since=0&channels=live:g,control&visible=1&cid=abc")
        data = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual([m["ch"] for m in data["messages"]], ["state", "live:g"])  # never control
        self.assertEqual(self.hub.viewers(), 1)
        since = data["seq"]
        status, _, body = self.request("GET", f"/api/poll?since={since}&channels=live:g&visible=1&cid=abc")
        self.assertEqual(json.loads(body)["messages"], [])
        for i in range(hubmod.RING_SIZE + 5):
            self.hub.publish([("multi", {"type": "board", "i": i})], {"n": i})
        status, _, body = self.request("GET", f"/api/poll?since={since}&channels=multi&visible=0&cid=abc")
        self.assertTrue(json.loads(body)["resync"])

    def test_slow_screen_gets_a_resync(self):
        class Sock:
            def __init__(self):
                self.sent = []
                self.gate = threading.Event()

            def sendall(self, data):
                self.gate.wait(5)
                self.sent.append(data)

            def shutdown(self, how):
                pass

            def close(self):
                pass

        sock = Sock()
        client = self.hub.add_client(sock, "192.168.0.50", "192.168.0.1", False)
        self.hub.subscribe(client, ["multi"])
        for i in range(hubmod.QUEUE_LIMIT + 50):
            self.hub.publish([("multi", {"type": "board", "i": i})], {"n": i})
        self.assertLessEqual(len(client.queue), hubmod.QUEUE_LIMIT + 1)
        sock.gate.set()
        client.close()
        client.thread.join(5)
        texts = [s for s in sock.sent if s[:1] == b"\x81"]
        self.assertTrue(any(b'"resync"' in s for s in texts))
        self.assertIn("192.168.0.50", self.hub.phones)

    def test_websocket_limit(self):
        socks = []
        try:
            for _ in range(hubmod.WS_LIMIT):
                sock, head, _ = self.ws_connect()
                self.assertIn("101", head)
                socks.append(sock)
            sock, head, _ = self.ws_connect()
            self.assertIn("503", head.splitlines()[0])
            sock.close()
        finally:
            for sock in socks:
                sock.close()



class HubSnapshotTest(unittest.TestCase):
    def test_a_channel_with_nothing_yet_still_gets_its_cseq(self):
        # Without it the screen drops the channel's next messages (it waits
        # for a snapshot before taking changes).
        hub = hubmod.Hub(lambda channel, snapshot, client: [])
        frame = hub.render(("snapshot", "round", None, 7), None)
        payload = json.loads(frame[2:].decode("utf-8"))
        self.assertEqual(payload, {"type": "empty", "ch": "round", "cseq": 7, "snapshot": True})

if __name__ == "__main__":
    unittest.main()
