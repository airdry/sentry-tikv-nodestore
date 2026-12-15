use std::path::PathBuf;
use std::time::Duration;

use pyo3::prelude::*;
use tikv_client::Error as TikvClientError;
use tikv_client::RawClient as TikvRawClient;

use crate::config::RawClientConfig;
use crate::error::{config_error, to_pyerr, ClientError};
use crate::runtime::runtime;

/// Synchronous RawKV client bound to a TiKV cluster.
///
/// Every method releases the GIL while talking to TiKV.
#[pyclass(module = "sentry_tikv_nodestore._native")]
pub struct RawClient {
    client: TikvRawClient,
    pd_endpoints: Vec<String>,
    timeout: Duration,
}

#[pymethods]
impl RawClient {
    #[new]
    #[pyo3(signature = (pd_endpoints, timeout=None, grpc_max_decoding_message_size=None, ca_path=None, cert_path=None, key_path=None, keyspace=None))]
    // The signature mirrors the Python-facing keyword API one-to-one.
    #[expect(clippy::too_many_arguments)]
    fn new(
        py: Python<'_>,
        pd_endpoints: Vec<String>,
        timeout: Option<f64>,
        grpc_max_decoding_message_size: Option<usize>,
        ca_path: Option<PathBuf>,
        cert_path: Option<PathBuf>,
        key_path: Option<PathBuf>,
        keyspace: Option<String>,
    ) -> PyResult<Self> {
        let config = RawClientConfig::new(
            pd_endpoints,
            timeout,
            grpc_max_decoding_message_size,
            ca_path,
            cert_path,
            key_path,
            keyspace,
        )
        .map_err(|err| config_error(py, err.to_string()))?;
        let tikv_config = config.to_tikv_config();
        let pd_endpoints = config.pd_endpoints.clone();
        let timeout = config.timeout;

        let client = detached(py, || {
            let runtime = runtime()?;
            // `tikv-client` 0.4 does not apply `Config::with_timeout` while
            // establishing channels, so the deadline is enforced here.
            block_on_timeout(runtime, timeout, async {
                TikvRawClient::new_with_config(config.pd_endpoints, tikv_config).await
            })
        })?;

        Ok(Self {
            client,
            pd_endpoints,
            timeout,
        })
    }

    fn get(&self, py: Python<'_>, key: Vec<u8>) -> PyResult<Option<Vec<u8>>> {
        detached(py, || self.run(async { self.client.get(key).await }))
    }

    fn put(&self, py: Python<'_>, key: Vec<u8>, value: Vec<u8>) -> PyResult<()> {
        detached(py, || self.run(async { self.client.put(key, value).await }))
    }

    fn delete(&self, py: Python<'_>, key: Vec<u8>) -> PyResult<()> {
        detached(py, || self.run(async { self.client.delete(key).await }))
    }

    fn __repr__(&self) -> String {
        format!("RawClient(pd_endpoints={:?})", self.pd_endpoints)
    }
}

impl RawClient {
    /// Drives one RawKV request on the shared runtime, bounded by the configured timeout.
    ///
    /// Lives outside `#[pymethods]`: PyO3 rejects generic functions there.
    fn run<T>(
        &self,
        request: impl std::future::Future<Output = Result<T, TikvClientError>>,
    ) -> Result<T, ClientError> {
        block_on_timeout(runtime()?, self.timeout, request)
    }
}

/// Validates connection options without connecting; raises `TiKVError` when they are invalid.
#[pyfunction]
#[pyo3(signature = (pd_endpoints, timeout=None, grpc_max_decoding_message_size=None, ca_path=None, cert_path=None, key_path=None, keyspace=None))]
#[expect(clippy::too_many_arguments)]
pub(crate) fn validate_config(
    py: Python<'_>,
    pd_endpoints: Vec<String>,
    timeout: Option<f64>,
    grpc_max_decoding_message_size: Option<usize>,
    ca_path: Option<PathBuf>,
    cert_path: Option<PathBuf>,
    key_path: Option<PathBuf>,
    keyspace: Option<String>,
) -> PyResult<()> {
    RawClientConfig::new(
        pd_endpoints,
        timeout,
        grpc_max_decoding_message_size,
        ca_path,
        cert_path,
        key_path,
        keyspace,
    )
    .map_err(|err| config_error(py, err.to_string()))
    .map(|_config| ())
}

/// Runs `operation` on the shared runtime with the GIL released
/// and maps failures to the typed exception hierarchy.
fn detached<T: Send>(
    py: Python<'_>,
    operation: impl FnOnce() -> Result<T, ClientError> + Send,
) -> PyResult<T> {
    py.detach(operation).map_err(|err| to_pyerr(py, err))
}

/// Blocks on `operation` until it finishes or `timeout` elapses.
///
/// `tikv-client` 0.4 ignores `Config::with_timeout` while connecting to PD and
/// TiKV stores, so without this bound a blackholed endpoint hangs for as long as
/// the OS TCP connect timeout.
fn block_on_timeout<T>(
    runtime: &tokio::runtime::Runtime,
    timeout: Duration,
    operation: impl std::future::Future<Output = Result<T, TikvClientError>>,
) -> Result<T, ClientError> {
    runtime.block_on(async {
        match tokio::time::timeout(timeout, operation).await {
            Ok(result) => result.map_err(ClientError::from),
            Err(_elapsed) => Err(ClientError::Timeout),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pd_endpoints() -> Vec<String> {
        match std::env::var("TIKV_PD_ENDPOINTS") {
            Ok(endpoints) => endpoints.split(',').map(str::to_owned).collect(),
            Err(_) => panic!("TIKV_PD_ENDPOINTS is not set; run via `mise run test-integration`"),
        }
    }

    fn live_client(py: Python<'_>) -> RawClient {
        RawClient::new(py, pd_endpoints(), None, None, None, None, None, None).expect("client")
    }

    fn unique_key() -> Vec<u8> {
        let nanos = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        format!("cargo-test/{nanos}").into_bytes()
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn put_get_delete_roundtrip() {
        Python::attach(|py| {
            let client = live_client(py);
            let key = unique_key();
            client.put(py, key.clone(), b"value".to_vec()).unwrap();
            assert_eq!(
                client.get(py, key.clone()).unwrap(),
                Some(b"value".to_vec())
            );
            client.delete(py, key.clone()).unwrap();
            assert_eq!(client.get(py, key).unwrap(), None);
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn get_missing_key_returns_none() {
        Python::attach(|py| {
            let client = live_client(py);
            assert_eq!(client.get(py, unique_key()).unwrap(), None);
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn delete_missing_key_is_idempotent() {
        Python::attach(|py| {
            let client = live_client(py);
            let key = unique_key();
            client.delete(py, key.clone()).unwrap();
            client.delete(py, key).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn repr_lists_pd_endpoints() {
        Python::attach(|py| {
            let client = live_client(py);
            assert_eq!(
                client.__repr__(),
                format!("RawClient(pd_endpoints={:?})", pd_endpoints())
            );
        });
    }
}
