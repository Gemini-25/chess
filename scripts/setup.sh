#!/usr/bin/env bash
# scripts/setup.sh: see docs/run-guide.md. Options: scripts/setup.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[setup] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_setup.py" "$@"
