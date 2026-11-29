"""One-shot setup: build the engine, create the development venv, smoke check.

Started by scripts/setup.sh or scripts/setup.ps1:

    scripts/setup.sh                # build, .venv with python-chess, smoke check
    scripts/setup.sh --no-dev       # build and smoke check only (no .venv, no network)
    scripts/setup.sh --skip-build   # keep the binary that is there

Only `pip install` of python-chess uses the network. Nothing needs root.
"""

import argparse
import os
import subprocess
import sys
import time

import cec_common as c

TAG = "setup"


def build_engine(args):
    cargo = c.which("cargo")
    if not cargo:
        raise c.ScriptError(
            "cargo not found. Install the Rust toolchain (stable) from https://rustup.rs, "
            "open a new terminal and run this script again"
        )
    for tool in ("rustc", "cargo"):
        out = subprocess.run([tool, "--version"], capture_output=True, text=True, check=False)
        c.say(TAG, (out.stdout or out.stderr).strip())
    c.run(TAG, [cargo, "build", "--release"], cwd=c.ENGINE_DIR)


def setup_venv(args):
    venv_dir = os.path.abspath(args.venv)
    python = c.venv_python(venv_dir)
    if os.path.isfile(python):
        c.say(TAG, f"virtual environment exists: {venv_dir}")
    else:
        c.say(TAG, f"creating the virtual environment {venv_dir}")
        code = c.run(TAG, [sys.executable, "-m", "venv", venv_dir], check=False)
        if code != 0 or not os.path.isfile(python):
            raise c.ScriptError(
                "could not create the virtual environment. On Debian/Ubuntu install the venv module "
                "first (sudo apt install python3-venv), or run with --no-dev"
            )
    pip_ok = c.run(TAG, [python, "-m", "pip", "--version"], check=False) == 0
    if not pip_ok:
        # A venv made by uv has no pip; ensurepip brings it back.
        pip_ok = c.run(TAG, [python, "-m", "ensurepip", "--upgrade"], check=False) == 0
    if pip_ok:
        c.run(TAG, [python, "-m", "pip", "install", "--disable-pip-version-check", c.DEV_PACKAGE])
    elif c.which("uv"):
        c.run(TAG, [c.which("uv"), "pip", "install", "--python", python, c.DEV_PACKAGE])
    else:
        raise c.ScriptError(f"no pip in {venv_dir}; delete that folder and run this script again")
    out = subprocess.run(
        [python, "-c", "import chess, sys; print('python-chess', chess.__version__, 'on Python', sys.version.split()[0])"],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        raise c.ScriptError(f"python-chess is not importable in {venv_dir}: {out.stderr.strip()}")
    c.say(TAG, out.stdout.strip() + " (development tools only; the league does not need it)")
    return python


def smoke_engine(engine):
    started = time.monotonic()
    try:
        done = subprocess.run(
            [engine],
            input="uci\nisready\nquit\n",
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise c.ScriptError(f"the engine did not start: {exc}") from exc
    lines = done.stdout.splitlines()
    name = next((line for line in lines if line.startswith("id name")), "id name ?")
    if "uciok" not in lines or "readyok" not in lines:
        raise c.ScriptError(f"the engine did not answer uci/isready: {done.stdout[-500:]}{done.stderr[-500:]}")
    c.say(TAG, f"engine ok: {name[8:]} answered uciok and readyok in {time.monotonic() - started:.2f}s")


def smoke_game(python):
    started = time.monotonic()
    args = [
        python, "-m", "cec", "play",
        "--white", os.path.join(c.PROFILES_DIR, "standard.json"),
        "--black", os.path.join(c.PROFILES_DIR, "all5.json"),
        "--base-budget", "1000", "--referee", "every_move", "--quiet",
    ]
    c.say(TAG, f"$ {c.quote(args)}   (in league)")
    done = subprocess.run(args, cwd=c.LEAGUE_DIR, capture_output=True, text=True, timeout=300, check=False,
                          env=c.child_env())
    if done.returncode != 0:
        raise c.ScriptError(f"the test game failed (exit {done.returncode}):\n{done.stdout[-1500:]}{done.stderr[-1500:]}")
    for line in done.stdout.splitlines():
        if line.startswith(("white:", "result:", "budgets:", "engine build:")):
            c.say(TAG, "  " + line)
    c.say(TAG, f"runner ok: one game at B = 1,000 in {time.monotonic() - started:.1f}s")


def main():
    parser = argparse.ArgumentParser(prog="scripts/setup", description=__doc__.splitlines()[0])
    parser.add_argument("--no-dev", action="store_true", help="skip .venv and python-chess (no network)")
    parser.add_argument("--skip-build", action="store_true", help="do not run cargo build")
    parser.add_argument("--skip-smoke", action="store_true", help="do not run the smoke check")
    parser.add_argument("--venv", default=os.path.join(c.REPO_ROOT, ".venv"), help="virtual environment folder")
    args = parser.parse_args()

    c.say(TAG, f"repository: {c.REPO_ROOT}")
    c.say(TAG, f"Python {sys.version.split()[0]} at {sys.executable}")
    c.adopt_cargo_target(TAG)
    if args.skip_build:
        c.say(TAG, "skipping the build (--skip-build)")
    else:
        build_engine(args)
    engine = c.require_engine(TAG)
    c.say(TAG, f"engine binary: {engine}")

    runner_python = sys.executable
    if args.no_dev:
        c.say(TAG, "skipping .venv and python-chess (--no-dev); the league runs on this Python as it is")
    else:
        runner_python = setup_venv(args)

    if not args.skip_smoke:
        smoke_engine(engine)
        smoke_game(runner_python)

    stockfish = c.load_config().stockfish_path
    if os.path.isfile(stockfish) or c.which(stockfish):
        c.say(TAG, f"Stockfish found: {stockfish} (needed only by tools/m2_bcal.py and tools/m2_stockfish_external.py)")
    else:
        c.say(TAG, f"Stockfish not found at {stockfish}: only tools/m2_bcal.py and "
                   "tools/m2_stockfish_external.py need it ([stockfish] path in config/league.toml)")
    demo = "scripts\\demo.ps1" if c.IS_WINDOWS else "scripts/demo.sh"
    check = "scripts\\check.ps1" if c.IS_WINDOWS else "scripts/check.sh"
    print()
    print("Setup finished. Next steps (docs/run-guide.md has the details):")
    print(f"  {demo}            a few demo games, saved as PGN for a chess GUI")
    print(f"  {check}           engine tests, clippy and runner tests")
    print("  engine for a chess GUI: " + engine)
    return 0


if __name__ == "__main__":
    sys.exit(c.main_wrapper(TAG, main))
