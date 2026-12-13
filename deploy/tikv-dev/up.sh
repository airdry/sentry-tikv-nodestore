#!/usr/bin/env bash
# Start a single-node PD + TiKV (enable-ttl = true) on the stand and wait until
# TiKV is registered with PD. PD and TiKV advertise the host IP so that both
# containers and host processes (the test suite) reach them through the
# published ports.
#
# A cluster that is already running is reused as is; run `down.sh` first for a
# fresh one.
set -euo pipefail

: "${TIKV_IMAGE:=pingcap/tikv:v8.5.8}"
: "${PD_IMAGE:=pingcap/pd:v8.5.8}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
endpoint="$("$here/endpoint.sh")"
host_ip="${endpoint%:*}"

# The stand runs containers through k3s's containerd (`/etc/nerdctl/nerdctl.toml`),
# which only root can reach.
nerdctl() { sudo -n nerdctl "$@"; }

container_state() { nerdctl inspect -f '{{.State.Status}}' "$1" 2>/dev/null || true; }

if [ "$(container_state pd)" = "running" ] && [ "$(container_state tikv)" = "running" ]; then
    echo "Reusing the running pd and tikv containers"
else
    nerdctl rm -f tikv pd >/dev/null 2>&1 || true
    nerdctl volume rm tikv-data pd-data >/dev/null 2>&1 || true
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
fi

# TiKV registers with PD a few seconds after start; until then PD has no store
# and a client connecting successfully would still fail on its first request.
echo "Waiting for TiKV to register with PD at ${endpoint}"
for _ in $(seq 1 60); do
    if curl -fsS "http://${endpoint}/pd/api/v1/stores" 2>/dev/null | grep -q '"state_name": "Up"'; then
        echo "PD:     ${endpoint}"
        echo "TiKV:   ${host_ip}:20160"
        echo "export TIKV_PD_ENDPOINTS=${endpoint}"
        exit 0
    fi
    sleep 1
done
echo "error: TiKV did not register with PD within 60s" >&2
nerdctl logs tikv 2>&1 | tail -20 >&2
exit 1
