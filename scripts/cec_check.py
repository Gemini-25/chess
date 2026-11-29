"""Checks and tests: quick (default) or full.

Started by scripts/check.sh or scripts/check.ps1:

    scripts/check.sh            # cargo test --release, cargo clippy, runner unit tests, MCTS tables
    scripts/check.sh --full     # plus the milestone 1, 2 and 3 check tools
    scripts/check.sh --only runner-tests,uci-conformance

The full mode needs python-chess (scripts/setup without --no-dev). Nothing is
written into the repository except what cargo builds into engine/target; the
perft report of the full mode goes into the log folder, not reports/.
"""

import argparse
import os
import sys
import tempfile
import time

import cec_common as c

TAG = "check"

QUICK = ["cargo-test", "clippy", "runner-tests", "mcts-tables"]
FULL = QUICK + [
    "perft-report",
    "rules-cases",
    "uci-conformance",
    "difftest",
    "engine-checks",
    "runner-checks",
    "m3-engine-checks",
    "m3-runner-checks",
]


def commands(step, engine, jobs, logs, python):
    tool = lambda name: os.path.join(c.TOOLS_DIR, name)  # noqa: E731
    return {
        "cargo-test": (["cargo", "test", "--release"], c.ENGINE_DIR, False),
        "clippy": (["cargo", "clippy", "--release", "--all-targets", "--", "-D", "warnings"], c.ENGINE_DIR, False),
        "runner-tests": ([sys.executable, "-m", "unittest", "discover", "-s", "tests"], c.LEAGUE_DIR, False),
        "perft-report": ([sys.executable, tool("perft_report.py"), "--date", time.strftime("%Y-%m-%d"),
                          "--engine", engine, "--out", os.path.join(logs, "m1-perft.md")], c.REPO_ROOT, False),
        "rules-cases": ([python, tool("rules_cases.py"), "--engine", engine, "--jobs", str(jobs)], c.REPO_ROOT, True),
        "uci-conformance": ([python, tool("uci_conformance.py"), "--engine", engine], c.REPO_ROOT, True),
        "difftest": ([python, tool("difftest.py"), "--engine", engine, "--games", "3000", "--jobs", str(jobs)],
                     c.REPO_ROOT, True),
        "engine-checks": ([python, tool("m2_engine_checks.py"), "--engine", engine, "--jobs", str(min(jobs, 2))],
                          c.REPO_ROOT, True),
        "runner-checks": ([python, tool("m2_runner_checks.py")] + runner_sections(), c.REPO_ROOT, True),
        # The MCTS score table in the engine source matches its generator.
        "mcts-tables": ([sys.executable, tool("gen_mcts_tables.py"), "--check"], c.REPO_ROOT, False),
        # Robustness, determinism and node accounting of all five families
        # (the compat section is skipped: it needs the binary of an older commit).
        "m3-engine-checks": ([python, tool("m3_engine_checks.py"), "--engine", engine, "--jobs", str(min(jobs, 2))],
                             c.REPO_ROOT, True),
        "m3-runner-checks": ([sys.executable, tool("m3_runner_checks.py")], c.REPO_ROOT, False),
    }[step]


# Sections of tools/m2_runner_checks.py that run on Windows. The others need
# POSIX: adjudication, faults, events and wire start the engine through a
# "#!/bin/sh" wrapper file (Env.wrapper), determinism uses start_new_session
# and os.killpg. On Linux and macOS every section runs; determinism briefly
# runs three workers whatever --jobs says (the tool has no --jobs).
WINDOWS_RUNNER_SECTIONS = ["budget", "modes", "stockfish", "elo", "openings", "tools"]


def runner_sections():
    if not c.IS_WINDOWS:
        return []
    return ["--only", ",".join(WINDOWS_RUNNER_SECTIONS)]


def main():
    parser = argparse.ArgumentParser(prog="scripts/check", description=__doc__.splitlines()[0])
    parser.add_argument("--full", action="store_true", help="also run the check tools in tools/")
    parser.add_argument("--only", default=None, help="comma-separated steps: " + ",".join(FULL))
    parser.add_argument("--jobs", type=int, default=None,
                        help="parallel engines for the tools (default: logical cores - 1, at most 3)")
    parser.add_argument("--logs", default=None, help="log folder (default: a new cec-check-* folder in the system temp folder)")
    parser.add_argument("--keep-going", action="store_true", help="run the remaining steps after a failure")
    args = parser.parse_args()

    if args.only is not None:
        steps = [s.strip() for s in args.only.split(",") if s.strip()]
        if not steps:
            raise c.ScriptError(f"--only needs at least one step: {', '.join(FULL)}")
        for step in steps:
            if step not in FULL:
                raise c.ScriptError(f"unknown step {step!r}; steps: {', '.join(FULL)}")
    else:
        steps = FULL if args.full else QUICK
    if args.jobs is not None and args.jobs < 1:
        raise c.ScriptError("--jobs must be at least 1")
    jobs = args.jobs or min(3, c.cpu_jobs())
    if args.logs:
        logs = c.output_dir(os.path.abspath(args.logs), "--logs")
        os.makedirs(logs, exist_ok=True)
    else:
        logs = tempfile.mkdtemp(prefix="cec-check-")
    c.adopt_cargo_target(TAG)
    engine = c.engine_path()
    c.say(TAG, f"steps: {', '.join(steps)}; logs in {logs}")

    python = c.dev_python()
    results = []
    for step in steps:
        cmd, cwd, needs_chess = commands(step, engine, jobs, logs, python or sys.executable)
        if step in ("cargo-test", "clippy") and not c.which("cargo"):
            results.append((step, "skipped", "cargo not found (https://rustup.rs)", 0.0))
            continue
        if step == "clippy":
            probe = c.run(TAG, ["cargo", "clippy", "--version"], cwd=c.ENGINE_DIR, check=False)
            if probe != 0:
                results.append((step, "skipped", "clippy is not installed (rustup component add clippy)", 0.0))
                continue
        if needs_chess and python is None:
            results.append((step, "skipped", c.NEEDS_CHESS, 0.0))
            continue
        if step not in ("cargo-test", "clippy") and not os.path.isfile(engine):
            results.append((step, "failed", f"engine binary not found: {engine}", 0.0))
            if not args.keep_going:
                break
            continue
        if step == "runner-checks" and c.IS_WINDOWS:
            c.say(TAG, "Windows: runner-checks runs only " + ", ".join(WINDOWS_RUNNER_SECTIONS)
                  + " (the other sections need POSIX)")
        started = time.monotonic()
        code = c.run(TAG, cmd, cwd=cwd, log_path=os.path.join(logs, f"{step}.log"), check=False)
        seconds = time.monotonic() - started
        status = "passed" if code == 0 else "failed"
        results.append((step, status, f"exit code {code}" if code else "", seconds))
        c.say(TAG, f"{step}: {status} in {seconds:.0f}s")
        if code != 0 and not args.keep_going:
            break

    print()
    print("Summary:")
    for step, status, detail, seconds in results:
        took = f"{seconds:.0f}s" if seconds else ""
        print(f"  {step:<16} {status:<8} {took:>6}  {detail}")
    print(f"Logs: {logs}")
    failed = [r for r in results if r[1] == "failed"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
