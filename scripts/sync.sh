#!/usr/bin/env bash
# Rsync the project to the kubernetes-box stand (see AGENTS.md).
set -euo pipefail

REMOTE="${TIKV_STAND:-kubernetes-box}"
REMOTE_DIR="projects/sentry-tikv-nodestore"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
ssh "$REMOTE" "mkdir -p ~/$REMOTE_DIR"
rsync -az --delete \
    --exclude target --exclude .venv --exclude .git \
    --exclude __pycache__ --exclude .pytest_cache --exclude .ruff_cache \
    --exclude .import_linter_cache --exclude 'deploy/tikv-dev/data' \
    --exclude '*.so' \
    ./ "$REMOTE:$REMOTE_DIR/"
# rsync never deletes excluded files, so a stale extension would keep passing
# `test-python` after a source change. Drop it: `mise run build-extension` rebuilds.
ssh "$REMOTE" "rm -f ~/$REMOTE_DIR/python/sentry_tikv_nodestore/*.so"
