#!/usr/bin/env bash
# Start a single-node PD + TiKV (enable-ttl = true) with nerdctl on the stand.
# PD and TiKV advertise the host IP so that both containers and host processes
# (the test suite) reach them through the published ports.
set -euo pipefail

: "${TIKV_IMAGE:=pingcap/tikv:v8.5.8}"
: "${PD_IMAGE:=pingcap/pd:v8.5.8}"
: "${TIKV_DEV_HOST_IP:=$(hostname -I | awk '{print $1}')}"
host_ip="$TIKV_DEV_HOST_IP"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

nerdctl rm -f tikv pd >/dev/null 2>&1 || true
nerdctl volume create tikv-data >/dev/null 2>&1 || true
nerdctl volume create pd-data >/dev/null 2>&1 || true

nerdctl run -d --name pd \
    -p 2379:2379 -p 2380:2380 \
    -v pd-data:/data \
    "$PD_IMAGE" \
    --name pd \
    --data-dir /data/pd \
    --client-urls "http://0.0.0.0:2379" \
    --advertise-client-urls "http://${host_ip}:2379" \
    --peer-urls "http://0.0.0.0:2380" \
    --advertise-peer-urls "http://${host_ip}:2380" \
    --initial-cluster "pd=http://${host_ip}:2380"

nerdctl run -d --name tikv \
    -p 20160:20160 \
    -v tikv-data:/data \
    -v "$here/tikv.toml:/etc/tikv/tikv.toml:ro" \
    "$TIKV_IMAGE" \
    --addr "0.0.0.0:20160" \
    --advertise-addr "${host_ip}:20160" \
    --pd "${host_ip}:2379" \
    --data-dir /data \
    --config /etc/tikv/tikv.toml

echo "PD:     ${host_ip}:2379"
echo "TiKV:   ${host_ip}:20160"
echo "export TIKV_PD_ENDPOINTS=${host_ip}:2379"
