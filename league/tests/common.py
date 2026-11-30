"""Shared helpers of the runner tests.

The integration tests play real games with the `baseline` family at a small
budget (B = 2000), so the whole suite stays short. Set CEC_ENGINE to test
another binary than the configured one.
"""

import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LEAGUE = os.path.dirname(HERE)
if LEAGUE not in sys.path:
    sys.path.insert(0, LEAGUE)

from cec import profiles  # noqa: E402
from cec.config import Config  # noqa: E402

TEST_BUDGET = 2000
TEST_FAMILY = "baseline"
FAKE_ENGINE = os.path.join(HERE, "fake_engine.py")

# A few quiet opening positions (after 1.e4 e5, 1.d4 d5, 1.c4 e5, 1.Nf3 d5 2.g3).
OPENINGS = [
    {"id": 0, "fen": "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"},
    {"id": 1, "fen": "rnbqkbnr/ppp1pppp/8/3p4/3P4/8/PPP1PPPP/RNBQKBNR w KQkq - 0 2"},
    {"id": 2, "fen": "rnbqkbnr/pppp1ppp/8/4p3/2P5/8/PP1PPPPP/RNBQKBNR w KQkq - 0 2"},
    {"id": 3, "fen": "rnbqkbnr/ppp1pppp/8/3p4/8/5NP1/PPPPPP1P/RNBQKB1R b KQkq - 0 2"},
]


def make_config(base_budget=TEST_BUDGET, **overrides):
    """The league configuration with a small budget and a baseline referee."""
    merged = {"budget": {"base_budget": base_budget}, "referee": {"family": TEST_FAMILY}}
    for section, values in overrides.items():
        merged.setdefault(section, {}).update(values)
    return Config.load(overrides=merged)


def engine_available():
    path = make_config().engine_path
    return os.path.isfile(path) and os.access(path, os.X_OK)


def requires_engine(test_item):
    return unittest.skipUnless(engine_available(), "engine binary not built")(test_item)


def player(level=10, name=None, **personality):
    """A baseline-family player with every ability at `level`."""
    return {
        "profile": profiles.make_profile(
            name or f"all{level}", TEST_FAMILY, level, personality_values=personality or None
        )
    }


def fake_player(mode, at, marker=None, level=10, **fields):
    """A player whose engine is the fault-injecting proxy."""
    config = make_config()
    command = [sys.executable, FAKE_ENGINE, "--engine", config.engine_path, "--mode", mode, "--at", str(at)]
    if marker:
        command += ["--marker", marker]
    spec = player(level, name=f"fake-{mode}")
    spec["command"] = command
    spec.update(fields)
    return spec


def make_job(job_id="t", white=None, black=None, opening=0, seed=1, **fields):
    job = {
        "job_id": job_id,
        "white": white or player(10),
        "black": black or player(10),
        "opening": OPENINGS[opening % len(OPENINGS)],
        "seed": seed,
    }
    job.update(fields)
    return job


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="cec-test-")
        self.tmp = self._tmp.name
        # Registered first, so it runs last: cleanups run after tearDown in
        # reverse order, and a test's own cleanups (a writer thread, a
        # read-only connection) must close their files before the folder is
        # removed. Windows cannot delete a file that is still open.
        self.addCleanup(self._tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp, name)
