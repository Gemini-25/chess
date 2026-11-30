"""The hub: screens, their channels, and the way messages reach them
(docs/m5-spectator.md 9.3 - 9.5, 9.9, 9.10).

- Channels: state, control (screens with control rights only), round,
  multi, live:<gid>, standings, notices. Broadcast messages carry the
  channel `ch`, a per-channel sequence `cseq` and the global sequence `seq`.
- One lock: the room swaps its snapshot and hands over the messages of a
  step inside it; a subscription enqueues the channel's snapshot reference
  (with the channel's cseq of that moment) inside it. JSON is made outside
  the lock by the screen's send thread.
- A message's frame bytes are made once and shared by every screen.
- Every WebSocket screen has one send thread and a queue of at most 500
  items; when it overflows (a slow phone) the queue is dropped and a
  `resync` is sent instead.
- Polling screens read the ring of the last 2,000 broadcast messages
  (never the per-screen ones, never the control channel).
- Watching screens (6.6): a WebSocket screen whose page is visible and that
  was heard from within 25 s; a polling screen that polled with visible=1
  within 2 s.
"""

import collections
import ipaddress
import json
import socket
import threading
import time

from . import websocket as ws

QUEUE_LIMIT = 500
RING_SIZE = 2000
WS_LIMIT = 32
WS_HEARD_S = 25.0
POLL_HEARD_S = 2.0
TICK_S = 10.0
PING_S = 20.0
CLOSE_WAIT_S = 3.0
CHANNELS = ("state", "control", "round", "multi", "standings", "notices")


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def channel_ok(channel):
    if channel in CHANNELS:
        return True
    return channel.startswith("live:") and 0 < len(channel) - 5 <= 64


def is_loopback(address):
    try:
        return ipaddress.ip_address(address.split("%")[0]).is_loopback
    except ValueError:
        return False


class Client:
    """One WebSocket screen."""

    def __init__(self, hub, sock, remote, local, can_control):
        self.hub = hub
        self.sock = sock
        self.remote = remote
        self.local = local
        self.can_control = can_control
        self.token = None
        self.channels = {"state"}
        self.visible = True
        self.last_heard = hub.monotonic()
        self.queue = collections.deque()
        self.cond = threading.Condition()
        self.closing = False
        self.closed = False
        self.thread = None
        self.loopback = is_loopback(remote)

    @property
    def control(self):
        return self.can_control or self.token is not None

    def enqueue(self, item, force=False):
        """item: frame bytes, or ("snapshot", channel, snapshot, cseq), or
        ("json", dict) for a per-screen message."""
        with self.cond:
            if self.closed:
                return
            if not force and len(self.queue) >= QUEUE_LIMIT:
                self.queue.clear()
                self.queue.append((self.hub.monotonic(), ws.text_frame(dumps({"type": "resync"}))))
            self.queue.append((self.hub.monotonic(), item))
            self.cond.notify()

    def send_json(self, obj):
        self.enqueue(("json", obj))

    def close(self, code=ws.CLOSE_GOING_AWAY):
        """Sends a close frame after what is queued, then ends the sender."""
        self.enqueue(ws.close_frame(code), force=True)
        with self.cond:
            self.closing = True
            self.cond.notify()

    def start(self):
        self.thread = threading.Thread(target=self._send_loop, name="cec-ws-send", daemon=True)
        self.thread.start()

    def _send_loop(self):
        delay = self.hub.send_delay_s
        sent_close = False
        try:
            while True:
                with self.cond:
                    while not self.queue and not self.closing:
                        self.cond.wait(1.0)
                    if not self.queue and self.closing:
                        break
                    queued_at, item = self.queue.popleft()
                if delay:
                    wait = queued_at + delay - self.hub.monotonic()
                    if wait > 0:
                        time.sleep(wait)
                frame = self.hub.render(item, self)
                if frame is None:
                    continue
                self.sock.sendall(frame)
                if frame[:1] == b"\x88":
                    # A close frame: nothing more is sent. The handler
                    # thread still reads (and drains) and closes the socket;
                    # closing here with unread data would send a reset.
                    sent_close = True
                    try:
                        self.sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    break
        except OSError:
            pass
        finally:
            with self.cond:
                self.closed = True
                self.queue.clear()
            if not sent_close:
                try:
                    self.sock.close()
                except OSError:
                    pass


class Hub:
    def __init__(self, snapshot_messages, monotonic=time.monotonic, wall=time.time, send_delay_ms=0,
                 on_viewers=None):
        # snapshot_messages(channel, snapshot, client) -> list of dicts: the
        # messages that bring a screen up to date on a channel.
        self.snapshot_messages = snapshot_messages
        self.monotonic = monotonic
        self.wall = wall
        self.send_delay_s = send_delay_ms / 1000.0
        self.on_viewers = on_viewers
        self.lock = threading.Lock()
        self.seq = 0
        self.cseq = {}
        self.ring = collections.deque(maxlen=RING_SIZE)
        self.snapshot = None
        self.clients = set()
        self.polls = {}
        self.phones = set()
        self.phone_local = collections.OrderedDict()
        self._stop = threading.Event()
        self._ticker = None
        self.started_at = monotonic()

    # -- the room's side ------------------------------------------------------------------

    def publish(self, messages, snapshot):
        with self.lock:
            self.snapshot = snapshot
            for channel, message in messages:
                self.seq += 1
                cseq = self.cseq.get(channel, 0) + 1
                self.cseq[channel] = cseq
                out = dict(message)
                out["ch"] = channel
                out["cseq"] = cseq
                out["seq"] = self.seq
                text = dumps(out)
                if channel != "control":
                    self.ring.append((self.seq, channel, text))
                frame = None
                for client in self.clients:
                    if channel in client.channels:
                        if frame is None:
                            frame = ws.text_frame(text)
                        client.enqueue(frame)

    def viewers(self):
        now = self.monotonic()
        with self.lock:
            count = sum(
                1 for c in self.clients if c.visible and not c.closed and now - c.last_heard <= WS_HEARD_S
            )
            count += sum(1 for seen, visible in self.polls.values() if visible and now - seen <= POLL_HEARD_S)
        return count

    # -- screens ---------------------------------------------------------------------------

    def ws_count(self):
        with self.lock:
            return len(self.clients)

    def add_client(self, sock, remote, local, can_control):
        client = Client(self, sock, remote, local, can_control)
        with self.lock:
            if len(self.clients) >= WS_LIMIT:
                return None
            self.clients.add(client)
            self._note_remote(remote, local)
        client.start()
        return client

    def remove_client(self, client):
        with self.lock:
            self.clients.discard(client)
        self._viewers_changed()

    def _note_remote(self, remote, local):
        if not is_loopback(remote):
            self.phones.add(remote)
            if local:
                self.phone_local.pop(local, None)
                self.phone_local[local] = True

    def heard(self, client):
        client.last_heard = self.monotonic()

    def set_visible(self, client, visible):
        changed = client.visible != bool(visible)
        client.visible = bool(visible)
        client.last_heard = self.monotonic()
        if changed:
            self._viewers_changed()

    def _viewers_changed(self):
        if self.on_viewers is not None:
            try:
                self.on_viewers()
            except Exception:  # noqa: BLE001
                pass

    def subscribe(self, client, channels):
        """Registers channels and queues their snapshots (one lock with
        publish, so no change can slip in between)."""
        accepted = []
        with self.lock:
            for channel in channels:
                if not channel_ok(channel):
                    continue
                if channel == "control" and not client.control:
                    continue
                client.channels.add(channel)
                client.enqueue(("snapshot", channel, self.snapshot, self.cseq.get(channel, 0)))
                accepted.append(channel)
        return accepted

    def unsubscribe(self, client, channels):
        with self.lock:
            for channel in channels:
                if channel != "state":
                    client.channels.discard(channel)

    def render(self, item, client):
        """Frame bytes for a queue item (in the send thread)."""
        if isinstance(item, (bytes, bytearray)):
            return bytes(item)
        if item[0] == "json":
            return ws.text_frame(dumps(item[1]))
        _kind, channel, snapshot, cseq = item
        frames = []
        for message in self.snapshot_messages(channel, snapshot, client):
            out = dict(message)
            out["ch"] = channel
            out["cseq"] = cseq
            out["snapshot"] = True
            frames.append(ws.text_frame(dumps(out)))
        if not frames:
            # Nothing on the channel yet: the screen still learns the
            # channel's cseq, or it would drop the channel's next messages.
            frames.append(ws.text_frame(dumps({"type": "empty", "ch": channel, "cseq": cseq, "snapshot": True})))
        return b"".join(frames)

    # -- polling -------------------------------------------------------------------------

    def poll(self, since, channels, cid, visible, remote, local):
        """Broadcast messages after `since` on `channels`; None when
        `since` is older than the ring (the screen reads the snapshots
        again)."""
        now = self.monotonic()
        wanted = {c for c in channels if channel_ok(c) and c != "control"}
        wanted.add("state")
        with self.lock:
            if cid:
                self.polls[str(cid)[:64]] = (now, bool(visible))
                if len(self.polls) > 256:
                    for key, (seen, _v) in list(self.polls.items()):
                        if now - seen > 60:
                            del self.polls[key]
            self._note_remote(remote, local)
            current = self.seq
            if since > current:
                return {"seq": current, "messages": [], "resync": True}
            oldest = self.ring[0][0] if self.ring else current + 1
            if since + 1 < oldest and since < current:
                return {"seq": current, "messages": [], "resync": True}
            texts = [text for seq, channel, text in self.ring if seq > since and channel in wanted]
        return {"seq": current, "raw": texts}

    def snapshot_now(self):
        with self.lock:
            return self.snapshot, dict(self.cseq)

    def snapshot_with_seq(self):
        """(snapshot, {channel: cseq}, seq) of one moment."""
        with self.lock:
            return self.snapshot, dict(self.cseq), self.seq

    # -- liveness ---------------------------------------------------------------------------

    def start_ticker(self):
        self._ticker = threading.Thread(target=self._tick_loop, name="cec-ws-tick", daemon=True)
        self._ticker.start()

    def _tick_loop(self):
        last_ping = self.monotonic()
        while not self._stop.wait(TICK_S):
            tick = ws.text_frame(dumps({"type": "tick", "t": round(self.wall() * 1000)}))
            now = self.monotonic()
            ping = now - last_ping >= PING_S
            if ping:
                last_ping = now
            with self.lock:
                clients = list(self.clients)
            for client in clients:
                client.enqueue(tick)
                if ping:
                    client.enqueue(ws.ping_frame(b"cec"))
            self._viewers_changed()

    def close_all(self, code=ws.CLOSE_GOING_AWAY):
        self._stop.set()
        with self.lock:
            clients = list(self.clients)
        for client in clients:
            client.close(code)
        # One deadline for all screens (a stuck phone must not hold the
        # shutdown for 2 s each).
        deadline = self.monotonic() + CLOSE_WAIT_S
        for client in clients:
            if client.thread is not None:
                client.thread.join(max(0.0, deadline - self.monotonic()))
