# Shared part of the scripts/*.sh wrappers (sourced, not run).
# Finds the repository root and a Python 3.11+ interpreter:
#   $CEC_PYTHON, then .venv/bin/python, then python3 / python on PATH.
# The wrappers stay in the caller's folder: relative paths in the options are
# read from there.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPTS_DIR="$REPO_ROOT/scripts"

python_ok() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' >/dev/null 2>&1
}

find_python() {
    local candidate
    local candidates=()
    if [ -n "${CEC_PYTHON:-}" ]; then
        # An interpreter chosen on purpose is used or refused, never skipped.
        if command -v "$CEC_PYTHON" >/dev/null 2>&1 && python_ok "$CEC_PYTHON"; then
            candidates+=("$CEC_PYTHON")
        else
            echo "error: CEC_PYTHON=$CEC_PYTHON does not run Python 3.11 or newer; fix it or unset it." >&2
            return 1
        fi
    fi
    if [ "${1:-}" != "--no-venv" ] && [ -x "$REPO_ROOT/.venv/bin/python" ]; then
        candidates+=("$REPO_ROOT/.venv/bin/python")
    fi
    candidates+=(python3 python3.14 python3.13 python3.12 python3.11 python)
    for candidate in "${candidates[@]}"; do
        if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
            PYTHON="$(command -v "$candidate")"
            case "$PYTHON" in
                /*) ;;
                *) PYTHON="$PWD/$PYTHON" ;;
            esac
            return 0
        fi
    done
    echo "error: Python 3.11 or newer was not found (tried: ${candidates[*]})." >&2
    echo "       Install Python 3.11+ or set CEC_PYTHON to its path." >&2
    return 1
}
