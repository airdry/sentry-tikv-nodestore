#!/usr/bin/env bash
# Install the built wheel into a fresh, throwaway virtualenv — no Poetry, no
# Rust toolchain, no project venv — and run a full TiKVNodeStorage cycle
# against the live dev cluster through only what the wheel provides.
#
# Run via `mise run test-smoke` (it builds the wheel, starts the cluster, and
# exports TIKV_PD_ENDPOINTS).
set -euo pipefail

: "${TIKV_PD_ENDPOINTS:?is required; run via mise run test-smoke}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."

shopt -s nullglob
wheels=(target/wheels/*.whl)
shopt -u nullglob
if [ "${#wheels[@]}" -ne 1 ]; then
    echo "error: expected exactly one wheel in target/wheels, found ${#wheels[@]}" >&2
    exit 1
fi
wheel="${wheels[0]}"

case "$(basename "$wheel")" in
    *-cp312-abi3-manylinux*.whl) ;;
    *)
        echo "error: unexpected wheel tag (want *-cp312-abi3-manylinux*.whl): $(basename "$wheel")" >&2
        exit 1
        ;;
esac

venv_root="$(mktemp -d)"
trap 'rm -rf "$venv_root"' EXIT
python -m venv "$venv_root/venv"
"$venv_root/venv/bin/pip" install --quiet --no-deps --no-index "$wheel"

echo "Installed $(basename "$wheel") into a fresh virtualenv; running the smoke cycle"
"$venv_root/venv/bin/python" scripts/smoke_test.py
