#!/usr/bin/env bash
# scripts/watch.sh: see docs/run-guide.md. Options: scripts/watch.sh --help
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/common.sh"
find_python
echo "[watch] using $PYTHON" >&2
exec "$PYTHON" "$SCRIPTS_DIR/cec_watch.py" "$@"
