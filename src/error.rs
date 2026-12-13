use std::sync::OnceLock;

use pyo3::prelude::*;
use pyo3::types::PyType;
use tikv_client::Error as TikvClientError;
use tonic::Code;

/// Failure of a RawKV operation, converted to a Python exception with the GIL held.
pub(crate) enum ClientError {
    // Boxed: the tikv-client error enum is large, and `ClientError` is returned
    // from GIL-releasing closures where clippy flags oversized `Err` variants.
    Tikv(Box<TikvClientError>),
    Runtime(String),
}

impl From<TikvClientError> for ClientError {
    fn from(err: TikvClientError) -> Self {
        Self::Tikv(Box::new(err))
    }
}

impl From<String> for ClientError {
    fn from(message: String) -> Self {
        Self::Runtime(message)
    }
}

struct ExceptionTypes {
    base: Py<PyType>,
    timeout: Py<PyType>,
    connection: Py<PyType>,
    server: Py<PyType>,
}

static EXCEPTION_TYPES: OnceLock<ExceptionTypes> = OnceLock::new();

/// The exception classes live in the Python package (`exceptions.py`). Without
/// `abi3` PyO3 could subclass `PyException` in Rust directly; keeping them in
/// Python preserves the public exception surface for pure-Python users.
fn exception_types(py: Python<'_>) -> PyResult<&'static ExceptionTypes> {
    if let Some(types) = EXCEPTION_TYPES.get() {
        return Ok(types);
    }
    let module = py.import("sentry_tikv_nodestore.exceptions")?;
    let load = |name: &str| -> PyResult<Py<PyType>> {
        Ok(module.getattr(name)?.cast_into::<PyType>()?.unbind())
    };
    let types = ExceptionTypes {
        base: load("TiKVError")?,
        timeout: load("TiKVTimeoutError")?,
        connection: load("TiKVConnectionError")?,
        server: load("TiKVServerError")?,
    };
    Ok(EXCEPTION_TYPES.get_or_init(|| types))
}

pub(crate) fn config_error(py: Python<'_>, message: impl Into<String>) -> PyErr {
    PyErr::from_type(
        exception_types(py)
            .map(|types| types.base.bind(py).clone())
            .unwrap_or_else(|_| py.get_type::<pyo3::exceptions::PyRuntimeError>()),
        message.into(),
    )
}

/// Converts a client failure into the typed Python exception hierarchy.
pub(crate) fn to_pyerr(py: Python<'_>, err: ClientError) -> PyErr {
    let types = match exception_types(py) {
        Ok(types) => types,
        Err(err) => return err,
    };
    let (ty, message) = match err {
        ClientError::Runtime(message) => (&types.base, message),
        ClientError::Tikv(err) => classify(types, *err),
    };
    PyErr::from_type(ty.bind(py).clone(), message)
}

fn classify(types: &ExceptionTypes, err: TikvClientError) -> (&Py<PyType>, String) {
    match err {
        TikvClientError::GrpcAPI(status) => classify_status(types, status),
        // Transport-level failures: connection refused, TLS handshake, invalid endpoint URI.
        TikvClientError::Grpc(_) | TikvClientError::Io(_) | TikvClientError::Url(_) => {
            (&types.connection, err.to_string())
        }
        // `tikv-client` swallows per-endpoint transport failures while validating PD
        // endpoints and reports the aggregate as this internal error. The message is
        // prefixed with the source location, so match on the phrase, not equality.
        TikvClientError::InternalError { ref message }
            if message.contains(PD_UNREACHABLE_MESSAGE) =>
        {
            (&types.connection, err.to_string())
        }
        TikvClientError::Channel(_)
        | TikvClientError::Canceled(_)
        | TikvClientError::JoinError(_)
        | TikvClientError::InternalError { .. }
        | TikvClientError::StringError(_)
        | TikvClientError::InvalidSemver(_) => (&types.base, err.to_string()),
        // Region, key, column family and keyspace rejections come from a live server.
        _ => (&types.server, err.to_string()),
    }
}

const PD_UNREACHABLE_MESSAGE: &str = "PD cluster failed to respond";

fn classify_status(types: &ExceptionTypes, status: tonic::Status) -> (&Py<PyType>, String) {
    let message = status.to_string();
    match status.code() {
        // tonic reports gRPC deadline expiry as `Cancelled("Timeout expired")`.
        Code::DeadlineExceeded | Code::Cancelled => (&types.timeout, message),
        Code::Unavailable => (&types.connection, message),
        // tonic wraps transport errors as `Unknown` with a "transport error" description.
        Code::Unknown if message.contains("transport error") => (&types.connection, message),
        _ => (&types.server, message),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn error_name(py: Python<'_>, err: ClientError) -> String {
        to_pyerr(py, err).get_type(py).name().unwrap().to_string()
    }

    fn grpc(status: tonic::Status) -> ClientError {
        ClientError::Tikv(Box::new(TikvClientError::GrpcAPI(status)))
    }

    /// Runs `f` with the interpreter up and the in-repo Python package
    /// importable. `cargo test` does not compile the extension module, so the
    /// pure-Python sources under `python/` must be put on `sys.path` manually.
    fn python_test<F: FnOnce(Python<'_>)>(f: F) {
        Python::attach(|py| {
            let sys = py.import("sys").expect("sys module");
            let path = sys.getattr("path").expect("sys.path");
            let root = format!("{}/python", env!("CARGO_MANIFEST_DIR"));
            let present = path
                .call_method1("__contains__", (&root,))
                .and_then(|found| found.extract::<bool>())
                .unwrap_or(false);
            if !present {
                path.call_method1("append", (&root,))
                    .expect("sys.path.append");
            }
            f(py)
        });
    }

    #[test]
    fn deadline_exceeded_maps_to_timeout() {
        python_test(|py| {
            let err = grpc(tonic::Status::deadline_exceeded("slow"));
            assert_eq!(error_name(py, err), "TiKVTimeoutError");
        });
    }

    #[test]
    fn tonic_timeout_expiry_maps_to_timeout() {
        python_test(|py| {
            let err = grpc(tonic::Status::cancelled("Timeout expired"));
            assert_eq!(error_name(py, err), "TiKVTimeoutError");
        });
    }

    #[test]
    fn unavailable_maps_to_connection_error() {
        python_test(|py| {
            let err = grpc(tonic::Status::unavailable("down"));
            assert_eq!(error_name(py, err), "TiKVConnectionError");
        });
    }

    #[test]
    fn transport_error_status_maps_to_connection_error() {
        python_test(|py| {
            let err = grpc(tonic::Status::unknown("transport error"));
            assert_eq!(error_name(py, err), "TiKVConnectionError");
        });
    }

    #[test]
    fn unreachable_pd_cluster_maps_to_connection_error() {
        python_test(|py| {
            let err = ClientError::Tikv(Box::new(TikvClientError::InternalError {
                message: PD_UNREACHABLE_MESSAGE.to_owned(),
            }));
            assert_eq!(error_name(py, err), "TiKVConnectionError");
        });
    }

    #[test]
    fn other_internal_errors_map_to_base_error() {
        python_test(|py| {
            let err = ClientError::Tikv(Box::new(TikvClientError::InternalError {
                message: "duplicated PD endpoint".to_owned(),
            }));
            assert_eq!(error_name(py, err), "TiKVError");
        });
    }

    #[test]
    fn server_rejections_map_to_server_error() {
        python_test(|py| {
            let err = grpc(tonic::Status::permission_denied("nope"));
            assert_eq!(error_name(py, err), "TiKVServerError");
        });
    }

    #[test]
    fn keyspace_not_found_maps_to_server_error() {
        python_test(|py| {
            let err = ClientError::Tikv(Box::new(TikvClientError::KeyspaceNotFound(
                "missing".to_owned(),
            )));
            assert_eq!(error_name(py, err), "TiKVServerError");
        });
    }

    #[test]
    fn io_error_maps_to_connection_error() {
        python_test(|py| {
            let err = ClientError::Tikv(Box::new(TikvClientError::Io(std::io::Error::other(
                "socket",
            ))));
            assert_eq!(error_name(py, err), "TiKVConnectionError");
        });
    }

    #[test]
    fn runtime_failure_maps_to_base_error() {
        python_test(|py| {
            let err = ClientError::Runtime("no runtime".to_owned());
            assert_eq!(error_name(py, err), "TiKVError");
        });
    }

    #[test]
    fn python_exception_hierarchy_is_loaded() {
        python_test(|py| {
            let types = exception_types(py).expect("exceptions module");
            for specific in [&types.timeout, &types.connection, &types.server] {
                assert!(specific.bind(py).is_subclass(types.base.bind(py)).unwrap());
            }
        });
    }
}
