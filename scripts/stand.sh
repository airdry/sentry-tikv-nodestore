#!/usr/bin/env bash
# Sync the project to the stand and run a mise task there.
# Usage: scripts/stand.sh <mise task> [args...]
set -euo pipefail

REMOTE="${TIKV_STAND:-kubernetes-box}"
REMOTE_DIR="projects/sentry-tikv-nodestore"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
scripts/sync.sh
# Non-interactive ssh does not source the remote profile, so the per-user tool
# installs (mise, rustup) must be put on PATH explicitly.
exec ssh -t "$REMOTE" "export PATH=\"\$HOME/.local/bin:\$HOME/.cargo/bin:\$PATH\"; cd ~/$REMOTE_DIR && mise trust --quiet && mise run $*"
