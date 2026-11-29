#!/usr/bin/env bash
# scripts/view.sh: see docs/run-guide.md. Options: scripts/view.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[view] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_viewer.py" "$@"
