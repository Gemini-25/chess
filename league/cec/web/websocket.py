"""RFC 6455 WebSocket: the handshake and the frames, nothing else
(docs/m5-spectator.md 9.3). No extensions (no compression), no
subprotocols.

Server frames are single unmasked FIN frames. Client frames must be masked;
fragmented messages are joined, control frames in between are handed to a
callback. Messages are limited to 64 KiB. Close codes 1005, 1006 and 1015
are never sent (they must not appear on the wire).
"""

import base64
import hashlib
import struct

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA
CONTROL_OPS = (OP_CLOSE, OP_PING, OP_PONG)
DATA_OPS = (OP_CONT, OP_TEXT, OP_BINARY)

MAX_MESSAGE = 64 * 1024
MAX_CONTROL = 125

CLOSE_NORMAL = 1000
CLOSE_GOING_AWAY = 1001
CLOSE_PROTOCOL = 1002
CLOSE_UNSUPPORTED = 1003
CLOSE_BAD_DATA = 1007
CLOSE_TOO_BIG = 1009
# Codes that are reserved for reporting and must never be sent.
UNSENDABLE = frozenset((1005, 1006, 1015))


class ProtocolError(Exception):
    """The peer broke the protocol; `code` is the close code to answer."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class ConnectionClosed(Exception):
    """The stream ended (or timed out) in the middle of a frame."""


# -- handshake ---------------------------------------------------------------------------


def accept_key(key):
    """Sec-WebSocket-Accept for a Sec-WebSocket-Key."""
    digest = hashlib.sha1((key + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def header_tokens(value):
    return [token.strip().lower() for token in (value or "").split(",") if token.strip()]


def check_handshake(headers):
    """Checks an upgrade request. Returns (status, extra headers, key):
    status 101 when the handshake may go on, 400 for a malformed request,
    426 for another version."""
    if "websocket" not in header_tokens(headers.get("Upgrade")):
        return 400, {}, None
    if "upgrade" not in header_tokens(headers.get("Connection")):
        return 400, {}, None
    if (headers.get("Sec-WebSocket-Version") or "").strip() != "13":
        return 426, {"Sec-WebSocket-Version": "13"}, None
    key = (headers.get("Sec-WebSocket-Key") or "").strip()
    try:
        raw = base64.b64decode(key, validate=True)
    except (ValueError, base64.binascii.Error):
        return 400, {}, None
    if len(raw) != 16:
        return 400, {}, None
    return 101, {}, key


def handshake_response(key):
    """The 101 answer (bytes) for an accepted key."""
    return (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept_key(key)}\r\n"
        "\r\n"
    ).encode("ascii")


# -- frames we send ----------------------------------------------------------------------


def encode_frame(opcode, payload=b"", fin=True):
    """A server frame (never masked)."""
    if opcode in CONTROL_OPS and len(payload) > MAX_CONTROL:
        raise ValueError("control frames carry at most 125 bytes")
    first = (0x80 if fin else 0) | opcode
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", first, n)
    elif n < 1 << 16:
        head = struct.pack("!BBH", first, 126, n)
    else:
        head = struct.pack("!BBQ", first, 127, n)
    return head + payload


def text_frame(text):
    return encode_frame(OP_TEXT, text.encode("utf-8"))


def close_frame(code=None, reason=""):
    """A close frame; without a code an empty one. Codes that must not be
    sent (1005, 1006, 1015) are refused."""
    if code is None:
        return encode_frame(OP_CLOSE, b"")
    if code in UNSENDABLE or not 1000 <= code <= 4999:
        raise ValueError(f"close code {code} must not be sent")
    payload = struct.pack("!H", code) + reason.encode("utf-8")[:123]
    return encode_frame(OP_CLOSE, payload)


def pong_frame(payload=b""):
    return encode_frame(OP_PONG, payload)


def ping_frame(payload=b""):
    return encode_frame(OP_PING, payload)


def valid_close_code(code):
    """Codes a peer may send (RFC 6455 7.4)."""
    if code in (1000, 1001, 1002, 1003, 1007, 1008, 1009, 1010, 1011, 1012, 1013, 1014):
        return True
    return 3000 <= code <= 4999


# -- frames we receive ---------------------------------------------------------------------


def unmask(payload, mask):
    """XOR with the 4-byte mask, done as one integer operation."""
    n = len(payload)
    if n == 0:
        return b""
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


class FrameReader:
    """Reads client frames from a buffered binary stream (the handler's
    rfile; never mixed with recv on the socket)."""

    def __init__(self, stream, max_message=MAX_MESSAGE):
        self.stream = stream
        self.max_message = max_message

    def _exact(self, n):
        data = b""
        while len(data) < n:
            chunk = self.stream.read(n - len(data))
            if not chunk:
                raise ConnectionClosed("the stream ended")
            data += chunk
        return data

    def read_frame(self):
        """(fin, opcode, payload) of one frame, unmasked and checked."""
        b0, b1 = self._exact(2)
        fin = bool(b0 & 0x80)
        if b0 & 0x70:
            raise ProtocolError(CLOSE_PROTOCOL, "reserved bits set without an extension")
        opcode = b0 & 0x0F
        if opcode not in DATA_OPS and opcode not in CONTROL_OPS:
            raise ProtocolError(CLOSE_PROTOCOL, f"unknown opcode {opcode}")
        if not b1 & 0x80:
            raise ProtocolError(CLOSE_PROTOCOL, "client frames must be masked")
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._exact(8))
            if length >> 63:
                raise ProtocolError(CLOSE_PROTOCOL, "64-bit length with the top bit set")
        if opcode in CONTROL_OPS:
            if length > MAX_CONTROL:
                raise ProtocolError(CLOSE_PROTOCOL, "control frame longer than 125 bytes")
            if not fin:
                raise ProtocolError(CLOSE_PROTOCOL, "fragmented control frame")
        if length > self.max_message:
            raise ProtocolError(CLOSE_TOO_BIG, "message too big")
        mask = self._exact(4)
        payload = unmask(self._exact(length), mask)
        return fin, opcode, payload

    def read_message(self, on_control):
        """The next data message as ("text", str), or ("close", code,
        reason) when the peer closes. Control frames (also those between
        fragments) go to on_control(opcode, payload); a close frame ends
        the read."""
        parts = []
        size = 0
        started = None
        while True:
            fin, opcode, payload = self.read_frame()
            if opcode == OP_CLOSE:
                code, reason = parse_close(payload)
                return ("close", code, reason)
            if opcode in (OP_PING, OP_PONG):
                on_control(opcode, payload)
                continue
            if opcode == OP_CONT:
                if started is None:
                    raise ProtocolError(CLOSE_PROTOCOL, "continuation without a message")
            else:
                if started is not None:
                    raise ProtocolError(CLOSE_PROTOCOL, "new message inside a fragmented one")
                if opcode == OP_BINARY:
                    raise ProtocolError(CLOSE_UNSUPPORTED, "binary messages are not accepted")
                started = opcode
            size += len(payload)
            if size > self.max_message:
                raise ProtocolError(CLOSE_TOO_BIG, "message too big")
            parts.append(payload)
            if fin:
                data = b"".join(parts)
                try:
                    return ("text", data.decode("utf-8"))
                except UnicodeDecodeError:
                    raise ProtocolError(CLOSE_BAD_DATA, "text is not valid UTF-8") from None


def parse_close(payload):
    """(code or None, reason) of a close frame; a malformed one raises."""
    if not payload:
        return None, ""
    if len(payload) == 1:
        raise ProtocolError(CLOSE_PROTOCOL, "close frame with a one-byte body")
    (code,) = struct.unpack("!H", payload[:2])
    if not valid_close_code(code):
        raise ProtocolError(CLOSE_PROTOCOL, f"invalid close code {code}")
    try:
        reason = payload[2:].decode("utf-8")
    except UnicodeDecodeError:
        raise ProtocolError(CLOSE_BAD_DATA, "close reason is not valid UTF-8") from None
    return code, reason


def close_reply(code):
    """The frame answering a peer's close: its code back, or an empty
    close frame when it gave none."""
    if code is None or code in UNSENDABLE:
        return close_frame(None)
    return close_frame(code)


def client_frame(opcode, payload=b"", fin=True, mask=b"\x01\x02\x03\x04", rsv=0):
    """A client frame (tests only): masked unless `mask` is None."""
    first = (0x80 if fin else 0) | (rsv << 4) | opcode
    bit = 0x80 if mask is not None else 0
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", first, bit | n)
    elif n < 1 << 16:
        head = struct.pack("!BBH", first, bit | 126, n)
    else:
        head = struct.pack("!BBQ", first, bit | 127, n)
    if mask is None:
        return head + payload
    return head + mask + unmask(payload, mask)
