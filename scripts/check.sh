#!/usr/bin/env bash
# scripts/check.sh: see docs/run-guide.md. Options: scripts/check.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[check] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_check.py" "$@"
