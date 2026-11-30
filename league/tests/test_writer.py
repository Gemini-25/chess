"""Unit tests: the writer thread (one place writes, in order)."""

import threading
import unittest

import common
from cec.writer import Writer, WriterError


class WriterTest(common.TempDirTestCase):
    def test_order_results_and_errors(self):
        writer = Writer(self.path("w.sqlite")).start()
        self.addCleanup(writer.close)
        seen = []
        for i in range(50):
            writer.submit(lambda store, i=i: seen.append(i))
        self.assertEqual(writer.run(lambda store: len(seen)), 50)
        self.assertEqual(seen, list(range(50)))
        self.assertEqual(writer.run(lambda store: store.version), 3)
        with self.assertRaises(ZeroDivisionError):
            writer.run(lambda store: 1 / 0)
        errors = []
        writer.on_error = errors.append
        writer.submit(lambda store: [][1])
        writer.flush()
        self.assertEqual(writer.errors, 1)
        self.assertIn("IndexError", errors[0])
        # The thread goes on after an error.
        self.assertEqual(writer.run(lambda store: "alive"), "alive")

    def test_the_connection_belongs_to_the_writer_thread(self):
        writer = Writer(self.path("t.sqlite")).start()
        self.addCleanup(writer.close)
        store = writer.run(lambda store: store)
        self.assertNotEqual(writer.thread_id, threading.get_ident())
        import sqlite3

        with self.assertRaises(sqlite3.ProgrammingError):
            store.db.execute("SELECT 1")
        with self.assertRaises(WriterError):
            writer.run(lambda s: writer.run(lambda t: None))

    def test_close_writes_what_is_queued(self):
        writer = Writer(self.path("c.sqlite")).start()
        writer.submit(lambda store: store.db.execute(
            "INSERT INTO bc_meta (key, value) VALUES ('k', 'v')") and store.db.commit())
        writer.close()
        from cec.store import Store

        with Store(self.path("c.sqlite"), readonly=True) as store:
            self.assertEqual(store.db.execute("SELECT value FROM bc_meta WHERE key='k'").fetchone()[0], "v")
        with self.assertRaises(WriterError):
            writer.submit(lambda store: None)

    def test_unopenable_file(self):
        with self.assertRaises(WriterError):
            Writer(self.path("x.sqlite"), store_factory=lambda path: 1 / 0).start()


if __name__ == "__main__":
    unittest.main()
