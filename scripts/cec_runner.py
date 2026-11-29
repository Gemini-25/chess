"""The match runner's command line (python -m cec) from any folder.

Started by scripts/cec.sh, scripts/cec.ps1 or scripts/cec.cmd:

    scripts/cec.sh play --white profiles/test/standard.json --black profiles/test/attacker.json
    scripts/cec.sh batch jobs.json --db games.sqlite --run try
    scripts/cec.sh pgn --db data/demo/demo.sqlite --out demo.pgn
    scripts/cec.sh --help

It runs `python -m cec` with league/ on the module path, in the caller's
folder, with the Python the wrapper found (no .venv needed). Relative paths
are read from the caller's folder; profile paths that are not found there are
looked up from the repository root (the runner does that itself).
"""

import os
import subprocess
import sys

import cec_common as c

TAG = "cec"


def main():
    env = c.child_env()
    env["PYTHONPATH"] = c.LEAGUE_DIR + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    # -P: the caller's folder is not put on the module path (Python 3.11+).
    proc = subprocess.Popen([sys.executable, "-P", "-m", "cec"] + sys.argv[1:], env=env)
    try:
        return proc.wait()
    except KeyboardInterrupt:
        # The runner got the same Ctrl+C and stops on its own.
        try:
            return proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            return 130


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
