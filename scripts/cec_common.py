"""Shared helpers of the one-shot scripts in scripts/ (standard library only).

The wrappers (scripts/*.sh, scripts/*.ps1, scripts/*.cmd) only find a Python
3.11+ interpreter and start the matching cec_*.py file in the caller's folder;
everything else lives in Python so that Linux, macOS and Windows run the same
code. Relative paths in the options are read from the caller's folder.
"""

import codecs
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE_DIR = os.path.join(REPO_ROOT, "engine")
LEAGUE_DIR = os.path.join(REPO_ROOT, "league")
TOOLS_DIR = os.path.join(REPO_ROOT, "tools")
PROFILES_DIR = os.path.join(REPO_ROOT, "profiles", "test")
MIN_PYTHON = (3, 11)
IS_WINDOWS = os.name == "nt"
EXE = ".exe" if IS_WINDOWS else ""
# python-chess, the development aid installed into .venv by the setup script.
DEV_PACKAGE = "chess==1.11.2"


class ScriptError(Exception):
    """A problem the user has to fix; printed without a traceback."""


def say(tag, message):
    print(f"[{tag}] {message}", flush=True)


def require_python():
    if sys.version_info < MIN_PYTHON:
        raise ScriptError(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is needed (this is {sys.version.split()[0]})"
        )


def venv_python(venv_dir=None):
    venv_dir = venv_dir or os.path.join(REPO_ROOT, ".venv")
    if IS_WINDOWS:
        return os.path.join(venv_dir, "Scripts", "python.exe")
    return os.path.join(venv_dir, "bin", "python")


def load_config(path=None):
    """The runner's own configuration object (league/cec/config.py)."""
    if LEAGUE_DIR not in sys.path:
        sys.path.insert(0, LEAGUE_DIR)
    from cec.config import Config  # noqa: E402  (stdlib only)

    return Config.load(path)


def cargo_binary():
    """Where `cargo build --release` in engine/ puts the binary."""
    target = os.environ.get("CARGO_TARGET_DIR")
    if target:
        target = target if os.path.isabs(target) else os.path.join(ENGINE_DIR, target)
    else:
        target = os.path.join(ENGINE_DIR, "target")
    return os.path.normpath(os.path.join(target, "release", "cec-engine" + EXE))


def adopt_cargo_target(tag):
    """With CARGO_TARGET_DIR set, the binary is not where config/league.toml
    says. Point the runner (and the tools) at it through CEC_ENGINE for the
    processes this script starts, and tell the user."""
    if os.environ.get("CEC_ENGINE") or not os.environ.get("CARGO_TARGET_DIR"):
        return
    binary = cargo_binary()
    default = os.path.normpath(os.path.join(ENGINE_DIR, "target", "release", "cec-engine" + EXE))
    if binary != default:
        os.environ["CEC_ENGINE"] = binary
        say(tag, f"CARGO_TARGET_DIR is set: using CEC_ENGINE={binary} for this run")
        say(tag, "the runner reads CEC_ENGINE too; set it in your shell when you run python -m cec yourself")


def engine_path():
    return load_config().engine_path


def require_engine(tag):
    path = engine_path()
    if not os.path.isfile(path):
        raise ScriptError(
            f"engine binary not found: {path}\n"
            "  build it first: scripts/setup.sh (Windows: scripts\\setup.ps1), "
            "or `cargo build --release` in engine/"
        )
    return path


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def text_digest(document):
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def child_env():
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def has_module(python, module):
    try:
        done = subprocess.run(
            [python, "-c", f"import {module}"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def dev_python():
    """An interpreter that has python-chess, or None: the one running this
    script (CEC_PYTHON points the wrappers at it) or the repository's .venv."""
    for candidate in (sys.executable, venv_python()):
        if candidate and os.path.isfile(candidate) and has_module(candidate, "chess"):
            return candidate
    return None


NEEDS_CHESS = "needs python-chess: run scripts/setup (without --no-dev), or set CEC_PYTHON to a Python that has it"


def stockfish_found(path):
    """The runner starts Stockfish by the path the configuration gives
    (league/cec/config.py looks a bare name up on PATH first), so a file
    must be there."""
    return os.path.isfile(path)


def short(path):
    """A path below the repository as a relative path (for messages)."""
    text = str(path)
    if os.path.isabs(text) and inside(text, REPO_ROOT):
        return os.path.relpath(text, REPO_ROOT)
    return text


def quote(args):
    out = []
    for arg in args:
        arg = short(arg)
        out.append(f'"{arg}"' if (" " in arg or not arg) else arg)
    return " ".join(out)


def run(tag, args, cwd=REPO_ROOT, log_path=None, env=None, check=True):
    """Runs a command, streams its output to the console (and to `log_path`),
    returns the exit code. Progress lines that end in a carriage return are
    passed through as they come."""
    args = [str(a) for a in args]
    say(tag, f"$ {quote(args)}   (in {short(cwd) if cwd != REPO_ROOT else 'the repository root'})")
    log = None
    if log_path:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        log = open(log_path, "a", encoding="utf-8", newline="\n")
        log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} $ {quote(args)}\n")
        log.flush()
    try:
        proc = subprocess.Popen(
            args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env or child_env(),
        )
    except OSError as exc:
        if log:
            log.close()
        raise ScriptError(f"cannot start {args[0]}: {exc}") from exc
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    out = sys.stdout
    try:
        while True:
            chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
            if not chunk:
                break
            text = decoder.decode(chunk)
            out.write(text)
            out.flush()
            if log:
                log.write(text)
                log.flush()
        code = proc.wait()
    except KeyboardInterrupt:
        # The child got the same Ctrl+C; give it a moment to stop cleanly.
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
        if log:
            log.write("\n=== interrupted\n")
            log.close()
        raise
    if log:
        log.write(f"\n=== exit code {code}\n")
        log.close()
    if check and code != 0:
        raise ScriptError(f"command failed with exit code {code}: {quote(args)}")
    return code


def output_dir(path, option):
    """Checks an output folder given on the command line: it must not be a
    file and must not be inside the repository's .git folder."""
    if os.path.exists(path) and not os.path.isdir(path):
        raise ScriptError(f"{option} {path} is a file, not a folder")
    if inside(path, os.path.join(REPO_ROOT, ".git")):
        raise ScriptError(f"{option} must not be inside .git/")
    return path


def ensure_ignored_dir(path):
    """Creates `path`. A folder inside the repository that this call creates
    (or that is still empty) also gets a .gitignore that ignores everything in
    it, so that logs and exports never show up in git. A folder that already
    holds files is left as it is: a marker there could hide tracked work."""
    fresh = not os.path.isdir(path) or not os.listdir(path)
    os.makedirs(path, exist_ok=True)
    if fresh and inside(path, REPO_ROOT) and not same_path(path, REPO_ROOT):
        marker = os.path.join(path, ".gitignore")
        with open(marker, "w", encoding="utf-8", newline="\n") as handle:
            handle.write("# created by scripts/: generated files, not part of the repository\n*\n")


def same_path(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


def inside(path, folder):
    real = os.path.realpath(path)
    base = os.path.realpath(folder)
    return real == base or (real + os.sep).startswith(base + os.sep)


def cpu_jobs():
    """Logical cores (hyper-threads count) minus one."""
    return max(1, (os.cpu_count() or 2) - 1)


def main_wrapper(tag, func):
    try:
        require_python()
        return func()
    except ScriptError as exc:
        print(f"[{tag}] error: {exc}", file=sys.stderr, flush=True)
        return 2
    except KeyboardInterrupt:
        print(f"\n[{tag}] interrupted", file=sys.stderr, flush=True)
        return 130


def which(name):
    return shutil.which(name)
