use std::collections::HashMap;
use std::path::PathBuf;
use std::time::Duration;

use pyo3::prelude::*;
use std::ops::Bound;
use tikv_client::BoundRange;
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

    fn put_with_ttl(
        &self,
        py: Python<'_>,
        key: Vec<u8>,
        value: Vec<u8>,
        ttl_secs: u64,
    ) -> PyResult<()> {
        detached(py, || {
            self.run(async { self.client.put_with_ttl(key, value, ttl_secs).await })
        })
    }

    fn batch_put(&self, py: Python<'_>, pairs: Vec<(Vec<u8>, Vec<u8>)>) -> PyResult<()> {
        detached(py, || {
            self.run(async { self.client.batch_put(pairs).await })
        })
    }

    fn batch_put_with_ttl(
        &self,
        py: Python<'_>,
        pairs: Vec<(Vec<u8>, Vec<u8>)>,
        ttl_secs: u64,
    ) -> PyResult<()> {
        let ttl_count = pairs.len();
        detached(py, || {
            self.run(async {
                self.client
                    .batch_put_with_ttl(pairs, std::iter::repeat_n(ttl_secs, ttl_count))
                    .await
            })
        })
    }

    fn batch_delete(&self, py: Python<'_>, keys: Vec<Vec<u8>>) -> PyResult<()> {
        detached(py, || {
            self.run(async { self.client.batch_delete(keys).await })
        })
    }

    fn delete_range(
        &self,
        py: Python<'_>,
        start: Option<Vec<u8>>,
        end: Option<Vec<u8>>,
        include_start: bool,
        include_end: bool,
    ) -> PyResult<()> {
        let range = bound_range(start, end, include_start, include_end);
        detached(py, || {
            self.run(async { self.client.delete_range(range).await })
        })
    }

    #[pyo3(signature = (start, end, *, include_start=true, include_end=false, reverse=false, limit=1024))]
    #[expect(clippy::too_many_arguments)]
    fn scan(
        &self,
        py: Python<'_>,
        start: Option<Vec<u8>>,
        end: Option<Vec<u8>>,
        include_start: bool,
        include_end: bool,
        reverse: bool,
        limit: u32,
    ) -> PyResult<Vec<(Vec<u8>, Vec<u8>)>> {
        self.scan_inner(
            py,
            start,
            end,
            include_start,
            include_end,
            reverse,
            limit,
            false,
        )
    }

    #[pyo3(signature = (start, end, *, include_start=true, include_end=false, reverse=false, limit=1024))]
    #[expect(clippy::too_many_arguments)]
    fn scan_keys(
        &self,
        py: Python<'_>,
        start: Option<Vec<u8>>,
        end: Option<Vec<u8>>,
        include_start: bool,
        include_end: bool,
        reverse: bool,
        limit: u32,
    ) -> PyResult<Vec<Vec<u8>>> {
        self.scan_inner(
            py,
            start,
            end,
            include_start,
            include_end,
            reverse,
            limit,
            true,
        )
        .map(|pairs| pairs.into_iter().map(|(key, _)| key).collect())
    }

    fn with_cf(&self, py: Python<'_>, cf: &str) -> PyResult<Self> {
        let cf = tikv_client::ColumnFamily::try_from(cf)
            .map_err(|err| config_error(py, err.to_string()))?;
        Ok(Self {
            client: self.client.with_cf(cf),
            pd_endpoints: self.pd_endpoints.clone(),
            timeout: self.timeout,
        })
    }

    fn get_key_ttl_secs(&self, py: Python<'_>, key: Vec<u8>) -> PyResult<Option<u64>> {
        detached(py, || {
            self.run(async { self.client.get_key_ttl_secs(key).await })
        })
    }

    fn batch_get(&self, py: Python<'_>, keys: Vec<Vec<u8>>) -> PyResult<HashMap<Vec<u8>, Vec<u8>>> {
        detached(py, || {
            self.run(async {
                Ok(self
                    .client
                    .batch_get(keys)
                    .await?
                    .into_iter()
                    .map(|pair| {
                        let (key, value): (tikv_client::Key, tikv_client::Value) = pair.into();
                        (Vec::from(key), value)
                    })
                    .collect())
            })
        })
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

    /// Shared body of `scan` and `scan_keys`; `key_only` drops the values server-side.
    #[expect(clippy::too_many_arguments)]
    fn scan_inner(
        &self,
        py: Python<'_>,
        start: Option<Vec<u8>>,
        end: Option<Vec<u8>>,
        include_start: bool,
        include_end: bool,
        reverse: bool,
        limit: u32,
        key_only: bool,
    ) -> PyResult<Vec<(Vec<u8>, Vec<u8>)>> {
        // `tikv-client` cannot locate the last region of an open-ended range, so a
        // reverse scan would silently return nothing instead of the tail.
        if reverse && end.is_none() {
            return Err(config_error(
                py,
                "reverse scan requires an explicit `end` key",
            ));
        }
        // Only forward scans are paged; a reverse scan is bounded by one request.
        if reverse && limit > MAX_SCAN_PAGE {
            return Err(config_error(
                py,
                format!("reverse scan limit must not exceed {MAX_SCAN_PAGE}"),
            ));
        }
        detached(py, || {
            self.run(async {
                if reverse {
                    let range = bound_range(start, end, include_start, include_end);
                    return self
                        .scan_page(range, limit, true, key_only)
                        .await
                        .map_err(|err| *err);
                }
                self.scan_pages(start, end, include_start, include_end, limit, key_only)
                    .await
                    .map_err(|err| *err)
            })
        })
    }

    /// Reads one page of a scan; `key_only` drops the values server-side.
    async fn scan_page(
        &self,
        range: BoundRange,
        limit: u32,
        reverse: bool,
        key_only: bool,
    ) -> Result<Vec<(Vec<u8>, Vec<u8>)>, Box<TikvClientError>> {
        Ok(match (reverse, key_only) {
            (false, false) => into_pairs(self.client.scan(range, limit).await?),
            (true, false) => into_pairs(self.client.scan_reverse(range, limit).await?),
            (false, true) => self
                .client
                .scan_keys(range, limit)
                .await?
                .into_iter()
                .map(|key| (Vec::from(key), Vec::new()))
                .collect(),
            (true, true) => self
                .client
                .scan_keys_reverse(range, limit)
                .await?
                .into_iter()
                .map(|key| (Vec::from(key), Vec::new()))
                .collect(),
        })
    }

    /// Forward scan split into `MAX_SCAN_PAGE`-sized requests so `limit` is not
    /// capped by the server and only the requested rows are ever held in memory.
    async fn scan_pages(
        &self,
        start: Option<Vec<u8>>,
        end: Option<Vec<u8>>,
        include_start: bool,
        include_end: bool,
        limit: u32,
        key_only: bool,
    ) -> Result<Vec<(Vec<u8>, Vec<u8>)>, Box<TikvClientError>> {
        let mut result = Vec::new();
        let mut cursor = start;
        let mut cursor_inclusive = include_start;
        while result.len() < limit as usize {
            let page_limit = (limit - result.len() as u32).min(MAX_SCAN_PAGE);
            let range = bound_range(cursor.clone(), end.clone(), cursor_inclusive, include_end);
            let page = self.scan_page(range, page_limit, false, key_only).await?;
            let Some((last_key, _)) = page.last().cloned() else {
                break;
            };
            let page_len = page.len();
            result.extend(page);
            if page_len < page_limit as usize {
                break;
            }
            // The smallest key strictly after `last_key`: continue from there, inclusive.
            cursor = Some([last_key.as_slice(), &[0]].concat());
            cursor_inclusive = true;
        }
        Ok(result)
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

/// Largest page `tikv-client` accepts in one scan request.
const MAX_SCAN_PAGE: u32 = 10240;

/// Converts client pairs into plain byte tuples.
fn into_pairs(pairs: Vec<tikv_client::KvPair>) -> Vec<(Vec<u8>, Vec<u8>)> {
    pairs
        .into_iter()
        .map(|pair| {
            let (key, value): (tikv_client::Key, tikv_client::Value) = pair.into();
            (Vec::from(key), value)
        })
        .collect()
}

/// Builds a half-open-by-default range from optional byte bounds.
fn bound_range(
    start: Option<Vec<u8>>,
    end: Option<Vec<u8>>,
    include_start: bool,
    include_end: bool,
) -> BoundRange {
    let bound = |key: Vec<u8>, inclusive: bool| {
        if inclusive {
            Bound::Included(key.into())
        } else {
            Bound::Excluded(key.into())
        }
    };
    BoundRange::new(
        start.map_or(Bound::Unbounded, |key| bound(key, include_start)),
        end.map_or(Bound::Unbounded, |key| bound(key, include_end)),
    )
}

/// Runs `operation` on the shared runtime with the GIL released
/// and maps failures to the typed exception hierarchy.
pub(crate) fn detached<T: Send>(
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
    fn put_with_ttl_sets_a_readable_remaining_ttl() {
        Python::attach(|py| {
            let client = live_client(py);
            let key = unique_key();
            client
                .put_with_ttl(py, key.clone(), b"expiring".to_vec(), 300)
                .unwrap();

            let ttl = client.get_key_ttl_secs(py, key.clone()).unwrap();

            assert!(ttl.is_some_and(|secs| secs > 0 && secs <= 300));
            client.delete(py, key).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn get_key_ttl_secs_is_none_for_a_missing_key() {
        Python::attach(|py| {
            let client = live_client(py);
            assert_eq!(client.get_key_ttl_secs(py, unique_key()).unwrap(), None);
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_get_returns_only_existing_keys() {
        Python::attach(|py| {
            let client = live_client(py);
            let present = unique_key();
            let missing = unique_key();
            client.put(py, present.clone(), b"here".to_vec()).unwrap();

            let result = client
                .batch_get(py, vec![present.clone(), missing.clone()])
                .unwrap();

            assert_eq!(result, HashMap::from([(present.clone(), b"here".to_vec())]));
            client.delete(py, present).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_get_of_no_keys_is_empty() {
        Python::attach(|py| {
            let client = live_client(py);
            assert!(client.batch_get(py, Vec::new()).unwrap().is_empty());
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_put_writes_every_pair() {
        Python::attach(|py| {
            let client = live_client(py);
            let keys = [unique_key(), unique_key()];
            let pairs: Vec<(Vec<u8>, Vec<u8>)> = keys
                .iter()
                .map(|key| (key.clone(), b"batched".to_vec()))
                .collect();

            client.batch_put(py, pairs).unwrap();

            for key in keys {
                assert_eq!(
                    client.get(py, key.clone()).unwrap(),
                    Some(b"batched".to_vec())
                );
                client.delete(py, key).unwrap();
            }
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_put_with_ttl_applies_the_ttl_to_every_pair() {
        Python::attach(|py| {
            let client = live_client(py);
            let keys = [unique_key(), unique_key()];
            let pairs: Vec<(Vec<u8>, Vec<u8>)> = keys
                .iter()
                .map(|key| (key.clone(), b"expiring".to_vec()))
                .collect();

            client.batch_put_with_ttl(py, pairs, 600).unwrap();

            for key in keys {
                assert_eq!(client.get_key_ttl_secs(py, key.clone()).unwrap(), Some(600));
                client.delete(py, key).unwrap();
            }
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_put_of_no_pairs_is_a_no_op() {
        Python::attach(|py| {
            let client = live_client(py);
            client.batch_put(py, Vec::new()).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_delete_removes_present_keys_and_ignores_missing_ones() {
        Python::attach(|py| {
            let client = live_client(py);
            let present = unique_key();
            let missing = unique_key();
            client.put(py, present.clone(), b"doomed".to_vec()).unwrap();

            client
                .batch_delete(py, vec![present.clone(), missing.clone()])
                .unwrap();

            assert_eq!(client.get(py, present).unwrap(), None);
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn batch_delete_of_no_keys_is_a_no_op() {
        Python::attach(|py| {
            let client = live_client(py);
            client.batch_delete(py, Vec::new()).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn delete_range_honours_exclusive_bounds() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b", "/c"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            client
                .delete_range(py, Some(key("/b")), Some(key("/c")), true, false)
                .unwrap();

            assert_eq!(client.get(py, key("/a")).unwrap(), Some(b"v".to_vec()));
            assert_eq!(client.get(py, key("/b")).unwrap(), None);
            assert_eq!(client.get(py, key("/c")).unwrap(), Some(b"v".to_vec()));
            client
                .delete_range(py, Some(key("/a")), None, true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn delete_range_honours_inclusive_end() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            client
                .delete_range(py, Some(key("/a")), Some(key("/b")), true, true)
                .unwrap();

            assert_eq!(client.get(py, key("/a")).unwrap(), None);
            assert_eq!(client.get(py, key("/b")).unwrap(), None);
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_returns_pairs_in_key_order_up_to_the_limit() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b", "/c"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            let all = client
                .scan(
                    py,
                    Some(prefix.clone()),
                    Some(key("0")),
                    true,
                    false,
                    false,
                    10,
                )
                .unwrap();
            let first_two = client
                .scan(
                    py,
                    Some(prefix.clone()),
                    Some(key("0")),
                    true,
                    false,
                    false,
                    2,
                )
                .unwrap();

            assert_eq!(
                all.iter().map(|(key, _)| key.clone()).collect::<Vec<_>>(),
                vec![key("/a"), key("/b"), key("/c")]
            );
            assert_eq!(first_two.len(), 2);
            client
                .delete_range(py, Some(prefix.clone()), Some(key("0")), true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_honours_inclusive_bounds() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b", "/c"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            let exclusive = client
                .scan(
                    py,
                    Some(key("/b")),
                    Some(key("/c")),
                    false,
                    false,
                    false,
                    10,
                )
                .unwrap();
            let inclusive = client
                .scan(py, Some(key("/b")), Some(key("/c")), true, true, false, 10)
                .unwrap();

            assert!(exclusive.is_empty());
            assert_eq!(
                inclusive
                    .iter()
                    .map(|(key, _)| key.clone())
                    .collect::<Vec<_>>(),
                vec![key("/b"), key("/c")]
            );
            client
                .delete_range(py, Some(prefix.clone()), Some(key("0")), true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_in_reverse_returns_pairs_in_descending_key_order() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b", "/c"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            let reversed = client
                .scan(py, Some(key("/a")), Some(key("/c")), true, true, true, 10)
                .unwrap();

            assert_eq!(
                reversed
                    .iter()
                    .map(|(key, _)| key.clone())
                    .collect::<Vec<_>>(),
                vec![key("/c"), key("/b"), key("/a")]
            );
            client
                .delete_range(py, Some(prefix.clone()), Some(key("0")), true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_in_reverse_with_an_unbounded_end_is_rejected() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();

            // `tikv-client` cannot locate the last region of an open-ended range.
            let result = client.scan(py, Some(prefix), None, true, false, true, 10);

            assert!(result.is_err());
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_keys_returns_only_keys() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            for suffix in ["/a", "/b"] {
                client.put(py, key(suffix), b"v".to_vec()).unwrap();
            }

            let keys = client
                .scan_keys(
                    py,
                    Some(prefix.clone()),
                    Some(key("0")),
                    true,
                    false,
                    false,
                    10,
                )
                .unwrap();

            assert_eq!(keys, vec![key("/a"), key("/b")]);
            client
                .delete_range(py, Some(prefix.clone()), Some(key("0")), true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn scan_pages_past_the_single_request_limit() {
        Python::attach(|py| {
            let client = live_client(py);
            let prefix = unique_key();
            let key = |suffix: &str| [prefix.clone(), suffix.as_bytes().to_vec()].concat();
            let total = 10_250;
            for chunk in 0..11 {
                let pairs: Vec<(Vec<u8>, Vec<u8>)> = (chunk * 1000..(chunk + 1) * 1000)
                    .filter(|i| *i < total)
                    .map(|i| {
                        (
                            [prefix.clone(), format!("/{i:06}").into_bytes()].concat(),
                            b"v".to_vec(),
                        )
                    })
                    .collect();
                client.batch_put(py, pairs).unwrap();
            }

            let keys = client
                .scan_keys(
                    py,
                    Some(prefix.clone()),
                    Some(key("0")),
                    true,
                    false,
                    false,
                    total as u32,
                )
                .unwrap();

            assert_eq!(keys.len(), total);
            client
                .delete_range(py, Some(prefix.clone()), Some(key("0")), true, false)
                .unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn with_cf_reads_a_different_column_family() {
        Python::attach(|py| {
            let client = live_client(py);
            let key = unique_key();
            client.put(py, key.clone(), b"default-cf".to_vec()).unwrap();

            let write_cf = client.with_cf(py, "write").unwrap();

            assert_eq!(write_cf.get(py, key.clone()).unwrap(), None);
            assert_eq!(
                client.get(py, key.clone()).unwrap(),
                Some(b"default-cf".to_vec())
            );
            client.delete(py, key).unwrap();
        });
    }

    #[test]
    #[ignore = "needs a live TiKV cluster: run via `mise run test-integration`"]
    fn with_cf_rejects_an_unknown_column_family() {
        Python::attach(|py| {
            let client = live_client(py);
            assert!(client.with_cf(py, "nope").is_err());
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
