"""The writer thread: the one place that writes the database.

The spectator keeps the spec's "writes are gathered in one place" with one
thread that owns the writing `Store` (sqlite3 connections belong to the
thread that made them) and works through a queue in order:

    writer.submit(fn)      queue fn(store); returns at once
    writer.run(fn)         queue fn(store) and wait for its result (or error)
    writer.flush()         wait until everything queued so far is written

Everything that writes goes through here: games, broadcast positions, the
exhibition league's pairings, control log lines, the single-instance beat.
Because the queue is worked in order, a broadcast position queued after the
messages it describes were handed to the screens is never written before
them (docs/m5-spectator.md 4.1).
"""

import queue
import threading
import traceback

from .store import Store

_STOP = object()


class WriterError(Exception):
    """The writer thread could not open the database or has stopped."""


class Writer:
    def __init__(self, db_path, upgrade=True, on_error=None, store_factory=None):
        self.db_path = db_path
        self.upgrade = upgrade
        # on_error(text): called in the writer thread when a submitted
        # function raised (the error is not lost, the thread goes on).
        self.on_error = on_error
        self.store_factory = store_factory or (lambda path: Store(path, upgrade=self.upgrade))
        self.queue = queue.Queue()
        self.thread = None
        self.thread_id = None
        self._opened = threading.Event()
        self._open_error = None
        self.stopped = False
        self.errors = 0

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="cec-writer", daemon=True)
        self.thread.start()
        self._opened.wait()
        if self._open_error is not None:
            raise WriterError(f"cannot open {self.db_path}: {self._open_error}") from self._open_error
        return self

    def _loop(self):
        self.thread_id = threading.get_ident()
        try:
            store = self.store_factory(self.db_path)
        except BaseException as exc:  # noqa: BLE001 - reported to start()
            self._open_error = exc
            self._opened.set()
            return
        self.version = store.version
        self._opened.set()
        try:
            while True:
                item = self.queue.get()
                if item is _STOP:
                    break
                fn, box = item
                try:
                    value = fn(store)
                except BaseException as exc:  # noqa: BLE001 - kept for the caller or logged
                    if box is not None:
                        box["error"] = exc
                    else:
                        self.errors += 1
                        if self.on_error is not None:
                            try:
                                self.on_error("".join(traceback.format_exception(exc)))
                            except Exception:  # noqa: BLE001
                                pass
                else:
                    if box is not None:
                        box["value"] = value
                if box is not None:
                    box["done"].set()
        finally:
            store.close()
            self.stopped = True
            # Wake anybody still waiting on run().
            while True:
                try:
                    item = self.queue.get_nowait()
                except queue.Empty:
                    break
                if item is not _STOP and item[1] is not None:
                    item[1]["error"] = WriterError("the writer has stopped")
                    item[1]["done"].set()

    def submit(self, fn):
        """Queues fn(store); returns at once."""
        if self.stopped:
            raise WriterError("the writer has stopped")
        self.queue.put((fn, None))

    def run(self, fn, timeout=None):
        """Queues fn(store) and returns its result (raises its error)."""
        if self.stopped:
            raise WriterError("the writer has stopped")
        if threading.get_ident() == self.thread_id:
            raise WriterError("run() from the writer thread itself would wait forever")
        box = {"done": threading.Event()}
        self.queue.put((fn, box))
        if not box["done"].wait(timeout):
            raise WriterError("the writer did not answer in time")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def flush(self, timeout=None):
        """Waits until everything queued before this call is written."""
        self.run(lambda store: None, timeout)

    def close(self, timeout=30.0):
        """Writes what is queued, then stops the thread."""
        if self.thread is None or self.stopped:
            return
        self.queue.put(_STOP)
        self.thread.join(timeout)
