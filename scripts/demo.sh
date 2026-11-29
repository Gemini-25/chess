#!/usr/bin/env bash
# scripts/demo.sh: see docs/run-guide.md. Options: scripts/demo.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[demo] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_demo.py" "$@"
