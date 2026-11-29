"""Engine build identification.

The build hash is the git commit that last touched engine/ plus a dirty flag
(uncommitted changes under engine/). Because a dirty tree can hold many
different builds, the SHA-256 of the binary itself is recorded as well.
"""

import hashlib
import os
import subprocess

from .config import REPO_ROOT

UNKNOWN = "unknown"


def _git(args, cwd):
    try:
        done = subprocess.run(
            ["git"] + args,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8", "replace")


def file_sha256(path):
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return UNKNOWN
    return digest.hexdigest()


def engine_build_info(engine_path, repo_root=REPO_ROOT, source_dir="engine"):
    """Returns {"commit", "dirty", "label", "binary_sha256", "binary"}.

    `label` is what reports print: the first 12 characters of the commit,
    followed by "+dirty" when engine/ has uncommitted changes.
    """
    commit = UNKNOWN
    dirty = False
    out = _git(["log", "-1", "--format=%H", "--", source_dir], repo_root)
    if out and out.strip():
        commit = out.strip().splitlines()[0]
        status = _git(["status", "--porcelain", "--", source_dir], repo_root)
        dirty = bool(status and status.strip())
    label = commit[:12] if commit != UNKNOWN else UNKNOWN
    if dirty:
        label += "+dirty"
    return {
        "commit": commit,
        "dirty": dirty,
        "label": label,
        "binary_sha256": file_sha256(engine_path),
        "binary": os.path.abspath(engine_path),
    }
