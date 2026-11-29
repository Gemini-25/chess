#!/usr/bin/env bash
# scripts/m2-measure.sh: see docs/run-guide.md. Options: scripts/m2-measure.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[m2-measure] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_measure.py" "$@"
