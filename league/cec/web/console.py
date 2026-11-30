"""The terminal: one thread writes it, everybody else queues lines
(docs/m5-spectator.md 4.1, 9.7).

On Windows a click into the console window starts the quick-edit selection,
and a thread that writes to the console then blocks until a key is pressed.
If the broadcast room or an HTTP thread wrote directly, the broadcast would
stop. So all output goes into a bounded queue (1,000 lines); lines that do
not fit are dropped and counted, and the count is reported once there is
room again. Terminal text is English (ASCII): a redirected console on
Windows may use cp949 or cp1252.
"""

import os
import queue
import sys
import threading

from . import qr

QUEUE_LINES = 1000


class Console:
    def __init__(self, stream=None, tag="watch"):
        self.stream = stream if stream is not None else sys.stdout
        self.tag = tag
        self.queue = queue.Queue(maxsize=QUEUE_LINES)
        self.dropped = 0
        self._lock = threading.Lock()
        self.thread = threading.Thread(target=self._loop, name="cec-console", daemon=True)
        self.thread.start()

    def say(self, text):
        """Queues a tagged line (never blocks)."""
        self.raw(f"[{self.tag}] {text}")

    def raw(self, text):
        try:
            self.queue.put_nowait(text)
        except queue.Full:
            with self._lock:
                self.dropped += 1

    def _loop(self):
        while True:
            text = self.queue.get()
            if text is None:
                break
            with self._lock:
                dropped, self.dropped = self.dropped, 0
            try:
                if dropped:
                    self.stream.write(f"[{self.tag}] ({dropped} terminal lines were dropped)\n")
                self.stream.write(text + "\n")
                self.stream.flush()
            except (OSError, ValueError, UnicodeError):
                pass

    def close(self, timeout=2.0):
        try:
            self.queue.put(None, timeout=timeout)
        except queue.Full:
            return
        self.thread.join(timeout)


def is_terminal(stream):
    try:
        return stream.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def enable_vt(stream):
    """Turns on ANSI escape processing for a Windows console; True when the
    terminal understands it (always on other systems)."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        import msvcrt

        kernel32 = ctypes.windll.kernel32
        handle = msvcrt.get_osfhandle(stream.fileno())
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_virtual_terminal_processing = 0x0004
        if mode.value & enable_virtual_terminal_processing:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_virtual_terminal_processing))
    except (AttributeError, OSError, ValueError, ImportError):
        return False


def qr_lines(url, stream):
    """The QR code of `url` as terminal lines: ANSI colours when the stream
    is a terminal that can show them, "##" otherwise, nothing when the
    stream is not a terminal (a file, a pipe, CI)."""
    if not is_terminal(stream):
        return []
    try:
        matrix = qr.encode(url)
    except qr.QrError:
        return []
    return qr.terminal(matrix, vt=enable_vt(stream))
