use std::path::PathBuf;

use pyo3::prelude::*;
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
}

#[pymethods]
impl RawClient {
    #[new]
    #[pyo3(signature = (pd_endpoints, timeout=None, grpc_max_decoding_message_size=None, ca_path=None, cert_path=None, key_path=None, keyspace=None))]
    // The signature mirrors the Python-facing keyword API one-to-one.
    #[allow(clippy::too_many_arguments)]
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

        let client = py
            .detach(|| -> Result<TikvRawClient, ClientError> {
                let runtime = runtime()?;
                Ok(runtime.block_on(TikvRawClient::new_with_config(
                    config.pd_endpoints,
                    tikv_config,
                ))?)
            })
            .map_err(|err| to_pyerr(py, err))?;

        Ok(Self {
            client,
            pd_endpoints,
        })
    }

    fn get(&self, py: Python<'_>, key: Vec<u8>) -> PyResult<Option<Vec<u8>>> {
        py.detach(|| -> Result<Option<Vec<u8>>, ClientError> {
            Ok(runtime()?.block_on(self.client.get(key))?)
        })
        .map_err(|err| to_pyerr(py, err))
    }

    fn put(&self, py: Python<'_>, key: Vec<u8>, value: Vec<u8>) -> PyResult<()> {
        py.detach(|| -> Result<(), ClientError> {
            Ok(runtime()?.block_on(self.client.put(key, value))?)
        })
        .map_err(|err| to_pyerr(py, err))
    }

    fn delete(&self, py: Python<'_>, key: Vec<u8>) -> PyResult<()> {
        py.detach(|| -> Result<(), ClientError> {
            Ok(runtime()?.block_on(self.client.delete(key))?)
        })
        .map_err(|err| to_pyerr(py, err))
    }

    fn __repr__(&self) -> String {
        format!("RawClient(pd_endpoints={:?})", self.pd_endpoints)
    }
}
