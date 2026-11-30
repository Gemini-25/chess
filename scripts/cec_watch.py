"""The spectator: the exhibition league, live in a browser (docs/m5-spectator.md 15).

Started by scripts/watch.sh, scripts/watch.ps1 or scripts/watch.cmd:

    scripts/watch.sh                 # make the exhibition league or go on with it
    scripts/watch.sh --quick         # six players, B 2,000, a database of its own
    scripts/watch.sh --new           # a new exhibition league
    scripts/watch.sh --jobs 2 --no-open --port 8800

It checks the engine, creates data/watch/ (ignored by git) and runs
`python -m cec watch` in this process (league/cec/web/app.py). The worker
processes of the games are started with "spawn" and read this file again,
so sys.path is set at the top and the work happens under __main__ only.
Options: scripts/watch.sh --help.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LEAGUE = os.path.join(os.path.dirname(HERE), "league")
if LEAGUE not in sys.path:
    sys.path.insert(0, LEAGUE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import cec_common as c  # noqa: E402

TAG = "watch"


def main():
    argv = sys.argv[1:]
    if "-h" in argv or "--help" in argv:
        from cec.web.app import build_parser

        build_parser().print_help()
        return 0
    c.adopt_cargo_target(TAG)
    c.require_engine(TAG)
    c.ensure_ignored_dir(os.path.join(c.REPO_ROOT, "data", "watch"))
    from cec.web.app import main as watch_main

    return watch_main(argv)


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
