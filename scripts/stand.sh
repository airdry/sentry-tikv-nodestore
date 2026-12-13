#!/usr/bin/env bash
# Sync the project to the stand and run a mise task there.
# Usage: scripts/stand.sh <mise task> [args...]
set -euo pipefail

REMOTE="${TIKV_STAND:-kubernetes-box}"
REMOTE_DIR="projects/sentry-tikv-nodestore"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
scripts/sync.sh
exec ssh -t "$REMOTE" "cd ~/$REMOTE_DIR && mise trust --quiet && mise run $*"
