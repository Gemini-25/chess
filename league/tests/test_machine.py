"""Unit tests: every cell of the state tables (broadcast/machine.py)."""

import itertools
import unittest

import common  # noqa: F401
from cec.broadcast import machine


class MachineTest(unittest.TestCase):
    def test_round_table(self):
        for old, new in itertools.product(machine.ROUND_PHASES, repeat=2):
            if (old, new) in machine.ROUND_TRANSITIONS:
                machine.check_round(old, new)
            else:
                with self.assertRaises(machine.MachineError):
                    machine.check_round(old, new)
        for old, new in machine.ROUND_TRANSITIONS:
            self.assertIn(old, machine.ROUND_PHASES)
            self.assertIn(new, machine.ROUND_PHASES)
        # Nothing comes back from the end.
        self.assertFalse(any(old == "finished" for old, _ in machine.ROUND_TRANSITIONS))

    def test_game_table(self):
        for old, new in itertools.product(machine.GAME_PHASES, repeat=2):
            if (old, new) in machine.GAME_TRANSITIONS:
                machine.check_game(old, new)
            else:
                with self.assertRaises(machine.MachineError):
                    machine.check_game(old, new)
        # A game never goes back, and never leaves "done".
        order = {p: i for i, p in enumerate(machine.GAME_PHASES)}
        for old, new in machine.GAME_TRANSITIONS:
            self.assertLess(order[old], order[new])

    def test_clock_state_priority(self):
        cases = {
            # started, finished, waiting, paused, viewers, mode
            (False, False, False, False, True, "watch"): "idle",
            (True, True, True, True, False, "watch"): "finished",
            (True, False, True, True, False, "watch"): "paused",
            (True, False, True, False, False, "watch"): "waiting",
            (True, False, False, False, False, "watch"): "no_viewers",
            (True, False, False, False, False, "fast"): "running",
            (True, False, False, False, True, "watch"): "running",
        }
        for args, expected in cases.items():
            self.assertEqual(machine.clock_state(*args), expected, args)
        for args in itertools.product((False, True), (False, True), (False, True), (False, True), (False, True),
                                      machine.MODES):
            self.assertIn(machine.clock_state(*args), machine.CLOCK_STATES)
            self.assertIn(machine.clock_state(*args), machine.CLOCK_TEXT)


if __name__ == "__main__":
    unittest.main()
