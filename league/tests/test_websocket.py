"""Unit tests: RFC 6455 handshake and framing (web/websocket.py)."""

import io
import struct
import unittest

import common  # noqa: F401
from cec.web import websocket as ws


def reader(*frames, limit=ws.MAX_MESSAGE):
    return ws.FrameReader(io.BytesIO(b"".join(frames)), limit)


class HandshakeTest(unittest.TestCase):
    def headers(self, **extra):
        base = {
            "Upgrade": "websocket",
            "Connection": "keep-alive, Upgrade",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        }
        base.update(extra)
        return base

    def test_rfc_example(self):
        self.assertEqual(ws.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
        status, _, key = ws.check_handshake(self.headers())
        self.assertEqual((status, key), (101, "dGhlIHNhbXBsZSBub25jZQ=="))
        response = ws.handshake_response(key).decode("ascii")
        self.assertTrue(response.startswith("HTTP/1.1 101 Switching Protocols\r\n"))
        self.assertIn("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n", response)

    def test_refusals(self):
        self.assertEqual(ws.check_handshake(self.headers(Upgrade="h2c"))[0], 400)
        self.assertEqual(ws.check_handshake(self.headers(Connection="close"))[0], 400)
        status, extra, _ = ws.check_handshake(self.headers(**{"Sec-WebSocket-Version": "8"}))
        self.assertEqual((status, extra), (426, {"Sec-WebSocket-Version": "13"}))
        self.assertEqual(ws.check_handshake(self.headers(**{"Sec-WebSocket-Key": "abc"}))[0], 400)
        self.assertEqual(ws.check_handshake(self.headers(**{"Sec-WebSocket-Key": "!!!!"}))[0], 400)
        # Tokens are matched case-insensitively inside comma lists.
        self.assertEqual(ws.check_handshake(self.headers(Upgrade="WebSocket", Connection="Upgrade"))[0], 101)


class SendTest(unittest.TestCase):
    def test_lengths_7_16_64_bits(self):
        for size, header in ((0, 2), (125, 2), (126, 4), (65535, 4), (65536, 10), (70000, 10)):
            frame = ws.encode_frame(ws.OP_TEXT, b"x" * size)
            self.assertEqual(len(frame), header + size)
            self.assertEqual(frame[0], 0x81)
            self.assertFalse(frame[1] & 0x80)  # server frames are not masked
        self.assertEqual(ws.encode_frame(ws.OP_TEXT, b"x" * 126)[1:4], bytes([126]) + struct.pack("!H", 126))
        self.assertEqual(ws.encode_frame(ws.OP_TEXT, b"x" * 65536)[1:10], bytes([127]) + struct.pack("!Q", 65536))

    def test_text_and_control_frames(self):
        self.assertEqual(ws.text_frame("한"), b"\x81\x03" + "한".encode("utf-8"))
        self.assertEqual(ws.pong_frame(b"ab"), b"\x8a\x02ab")
        self.assertEqual(ws.close_frame(), b"\x88\x00")
        self.assertEqual(ws.close_frame(1001), b"\x88\x02\x03\xe9")
        with self.assertRaises(ValueError):
            ws.encode_frame(ws.OP_PING, b"x" * 126)

    def test_never_sends_reserved_close_codes(self):
        for code in (1005, 1006, 1015, 999, 5000):
            with self.assertRaises(ValueError):
                ws.close_frame(code)
        self.assertEqual(ws.close_reply(None), b"\x88\x00")
        self.assertEqual(ws.close_reply(1000), ws.close_frame(1000))
        self.assertEqual(ws.close_reply(4001), ws.close_frame(4001))


class ReceiveTest(unittest.TestCase):
    def read(self, *frames, **kw):
        controls = []
        message = reader(*frames, **kw).read_message(lambda op, data: controls.append((op, data)))
        return message, controls

    def test_masked_text_of_every_length(self):
        for size in (0, 1, 125, 126, 1000, 65535, 65536):
            text = "가" * (size // 3) + "a" * (size % 3)
            message, _ = self.read(ws.client_frame(ws.OP_TEXT, text.encode("utf-8"), mask=b"\x9a\x01\xff\x10"))
            self.assertEqual(message, ("text", text))

    def test_unmask(self):
        self.assertEqual(ws.unmask(b"\x7f\x9f\x4d\x51\x58", b"\x37\xfa\x21\x3d"), b"Hello")
        self.assertEqual(ws.unmask(b"", b"abcd"), b"")

    def test_fragments_with_a_ping_in_between(self):
        message, controls = self.read(
            ws.client_frame(ws.OP_TEXT, b"Hel", fin=False),
            ws.client_frame(ws.OP_PING, b"p1"),
            ws.client_frame(ws.OP_CONT, b"lo ", fin=False),
            ws.client_frame(ws.OP_PONG, b""),
            ws.client_frame(ws.OP_CONT, b"world"),
        )
        self.assertEqual(message, ("text", "Hello world"))
        self.assertEqual(controls, [(ws.OP_PING, b"p1"), (ws.OP_PONG, b"")])

    def test_split_utf8_across_fragments(self):
        data = "체스".encode("utf-8")
        message, _ = self.read(ws.client_frame(ws.OP_TEXT, data[:2], fin=False), ws.client_frame(ws.OP_CONT, data[2:]))
        self.assertEqual(message, ("text", "체스"))

    def test_close(self):
        message, _ = self.read(ws.client_frame(ws.OP_CLOSE, struct.pack("!H", 1000) + b"bye"))
        self.assertEqual(message, ("close", 1000, "bye"))
        message, _ = self.read(ws.client_frame(ws.OP_CLOSE, b""))
        self.assertEqual(message, ("close", None, ""))

    def assert_refused(self, code, *frames, **kw):
        with self.assertRaises(ws.ProtocolError) as caught:
            self.read(*frames, **kw)
        self.assertEqual(caught.exception.code, code)

    def test_refusals(self):
        self.assert_refused(1002, ws.client_frame(ws.OP_TEXT, b"hi", mask=None))
        self.assert_refused(1002, ws.client_frame(ws.OP_TEXT, b"hi", rsv=1))
        self.assert_refused(1002, ws.client_frame(ws.OP_TEXT, b"hi", rsv=4))
        self.assert_refused(1003, ws.client_frame(ws.OP_BINARY, b"\x00"))
        self.assert_refused(1007, ws.client_frame(ws.OP_TEXT, b"\xff\xfe"))
        self.assert_refused(1009, ws.client_frame(ws.OP_TEXT, b"x" * 2000), limit=1000)
        self.assert_refused(
            1009, ws.client_frame(ws.OP_TEXT, b"x" * 600, fin=False), ws.client_frame(ws.OP_CONT, b"x" * 600), limit=1000
        )
        self.assert_refused(1002, ws.client_frame(ws.OP_PING, b"x" * 126))
        self.assert_refused(1002, ws.client_frame(ws.OP_PING, b"x", fin=False))
        self.assert_refused(1002, ws.client_frame(ws.OP_CONT, b"x"))
        self.assert_refused(1002, ws.client_frame(ws.OP_TEXT, b"a", fin=False), ws.client_frame(ws.OP_TEXT, b"b"))
        self.assert_refused(1002, bytes([0x83, 0x80]) + b"\x00\x00\x00\x00")  # opcode 3 is reserved
        self.assert_refused(1002, ws.client_frame(ws.OP_CLOSE, b"\x03"))  # one-byte close body
        self.assert_refused(1002, ws.client_frame(ws.OP_CLOSE, struct.pack("!H", 1005)))
        self.assert_refused(1002, ws.client_frame(ws.OP_CLOSE, struct.pack("!H", 1006)))
        self.assert_refused(1007, ws.client_frame(ws.OP_CLOSE, struct.pack("!H", 1000) + b"\xff"))
        top_bit = bytes([0x81, 0xFF]) + struct.pack("!Q", 1 << 63) + b"\x00" * 4
        self.assert_refused(1002, top_bit)

    def test_truncated_stream(self):
        frame = ws.client_frame(ws.OP_TEXT, b"hello")
        with self.assertRaises(ws.ConnectionClosed):
            reader(frame[:-2]).read_message(lambda *a: None)


if __name__ == "__main__":
    unittest.main()
