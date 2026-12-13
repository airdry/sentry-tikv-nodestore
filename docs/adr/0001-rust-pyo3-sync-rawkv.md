# Build a sync-only Rust PyO3 RawKV client inside the nodestore package

## Status

accepted

_Amended 2026-12-13:_ the `abi3` floor moved from `py310` to `py312` to match the agreed Python floor, and `py.allow_threads` was renamed `py.detach` in PyO3 0.30. The implementation had drifted to a CPython-3.12-only wheel without `abi3`; the amendment restores this decision.

## Context

The official `tikv-client` Python package (`tikv/client-py` 0.0.4) lacks Python 3.12+ wheels, has no RawKV TTL support, and relies on an outdated `tikv/client-rust` revision. Pure-Python gRPC alternatives (`tikv-python`) depend on Python `grpcio` and `protobuf`, risking version conflicts inside Sentry's container, while Sentry's `NodeStorage` interface is strictly synchronous.

## Decision

We will build a single mixed Rust+Python `maturin` package (`abi3-py312`: one wheel for every CPython >= 3.12, so the same artifact installs into Sentry 25 and 26, which both run Python 3.13) that wraps `tikv/client-rust` (`RawClient` only, no `TransactionClient`) with an internal multi-threaded Tokio runtime, exposing synchronous GIL-releasing methods (`py.detach`) to Python and performing `zstd` compression in Rust so the wheel carries zero mandatory Python runtime dependencies.

## Considered Options

- **Official `tikv/client-py`**: Rejected because it has no RawKV TTL bindings, lacks modern Python wheels, and has been dormant since 2023.
- **Pure-Python `tikv-python`**: Rejected to avoid Python `grpcio`/`protobuf` dependency clashes inside Sentry images and to keep serialization/compression and network I/O in native Rust.
- **Separate `tikv-raw-client` package + `pyo3-asyncio` dual sync/async API**: Rejected to simplify shipping via `pip` into Sentry containers and avoid `pyo3-asyncio` overhead when Sentry only calls synchronous `NodeStorage` methods.

## Consequences

- Python auto-instrumentation (`opentelemetry-instrument`) cannot inspect Rust `tonic` gRPC calls automatically; the Python `RawClient` wrapper emits optional `opentelemetry.trace` spans at the Python boundary instead.
- Build and CI target Linux `x86_64` (`manylinux`, `abi3-py312`); local development edits sync to a Linux server for compilation and testing.
- The wheel metadata declares `Requires-Python: >=3.12`; the `cp312-abi3` tag is what makes it installable on newer CPython releases, so dropping `abi3` would silently narrow the supported range to exactly 3.12.
