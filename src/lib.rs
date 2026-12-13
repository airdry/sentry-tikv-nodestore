mod config;
mod error;
mod raw_client;
mod runtime;

use pyo3::prelude::*;

/// Native RawKV bindings for `sentry_tikv_nodestore`.
///
/// Python code should use `sentry_tikv_nodestore.raw_client.RawClient` instead of this module.
#[pymodule]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<raw_client::RawClient>()?;
    error::register(m)?;
    Ok(())
}
