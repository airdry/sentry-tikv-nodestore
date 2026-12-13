#!/usr/bin/env bash
# Stop the single-node PD + TiKV development cluster and drop its data.
set -euo pipefail

# The stand runs containers through k3s's containerd (`/etc/nerdctl/nerdctl.toml`),
# which only root can reach.
nerdctl() { sudo -n nerdctl "$@"; }

nerdctl rm -f tikv pd >/dev/null 2>&1 || true
nerdctl volume rm tikv-data pd-data >/dev/null 2>&1 || true
