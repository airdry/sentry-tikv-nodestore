mod config;
mod error;
mod payload;
mod raw_client;
mod runtime;

use pyo3::prelude::*;

/// Native RawKV bindings for `sentry_tikv_nodestore`.
///
/// Python code should use `sentry_tikv_nodestore.raw_client.RawClient` instead of this module.
#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    // The defaults are defined once in Rust and re-exported so the Python wrapper
    // can advertise them in its signature.
    m.add(
        "DEFAULT_TIMEOUT_SECONDS",
        config::DEFAULT_TIMEOUT.as_secs_f64(),
    )?;
    m.add(
        "DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE",
        config::DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE,
    )?;
    m.add_class::<raw_client::RawClient>()?;
    m.add_function(wrap_pyfunction!(raw_client::validate_config, m)?)?;
    m.add(
        "MAX_STORED_PAYLOAD_BYTES",
        payload::MAX_STORED_PAYLOAD_BYTES,
    )?;
    m.add_function(wrap_pyfunction!(payload::compress_payload, m)?)?;
    m.add_function(wrap_pyfunction!(payload::decompress_payload, m)?)?;
    Ok(())
}
