use pyo3::prelude::*;
use pyo3::sync::PyOnceLock;
use pyo3::types::PyType;
use tikv_client::Error as TikvClientError;
use tonic::Code;

/// Failure of a RawKV operation, converted to a Python exception with the GIL held.
pub(crate) enum ClientError {
    // Boxed: the tikv-client error enum is large, and `ClientError` is returned
    // from GIL-releasing closures where clippy flags oversized `Err` variants.
    Tikv(Box<TikvClientError>),
    /// The configured timeout elapsed before the operation completed.
    Timeout,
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

/// The exception classes of `sentry_tikv_nodestore.exceptions`.
///
/// They live in Python so the hierarchy stays importable without the extension
/// and can be extended from pure Python; the native module only looks them up.
struct ExceptionTypes {
    base: Py<PyType>,
    timeout: Py<PyType>,
    connection: Py<PyType>,
    server: Py<PyType>,
}

// `PyOnceLock` (not `std::sync::OnceLock`): the stored `Py<PyType>` handles are
// GIL-bound and are released at interpreter finalization.
static EXCEPTION_TYPES: PyOnceLock<ExceptionTypes> = PyOnceLock::new();

fn exception_types(py: Python<'_>) -> PyResult<&'static ExceptionTypes> {
    EXCEPTION_TYPES.get_or_try_init(py, || load_exception_types(py))
}

/// Loads the exception classes without touching the cache.
fn load_exception_types(py: Python<'_>) -> PyResult<ExceptionTypes> {
    let module = py.import("sentry_tikv_nodestore.exceptions")?;
    let load = |name: &str| -> PyResult<Py<PyType>> {
        Ok(module.getattr(name)?.cast_into::<PyType>()?.unbind())
    };
    Ok(ExceptionTypes {
        base: load("TiKVError")?,
        timeout: load("TiKVTimeoutError")?,
        connection: load("TiKVConnectionError")?,
        server: load("TiKVServerError")?,
    })
}

/// Builds a `TiKVError` for an invalid configuration.
///
/// `TiKVError` is the only config-error surface: when the exception hierarchy
/// itself cannot be imported, that import error is raised unchanged instead of
/// masking it with a generic runtime error.
pub(crate) fn config_error(py: Python<'_>, message: impl Into<String>) -> PyErr {
    match exception_types(py) {
        Ok(types) => PyErr::from_type(types.base.bind(py).clone(), message.into()),
        Err(err) => err,
    }
}

/// Converts a client failure into the typed Python exception hierarchy.
pub(crate) fn to_pyerr(py: Python<'_>, err: ClientError) -> PyErr {
    let types = match exception_types(py) {
        Ok(types) => types,
        Err(err) => return err,
    };
    let (ty, message) = match err {
        ClientError::Runtime(message) => (&types.base, message),
        ClientError::Timeout => (&types.timeout, REQUEST_TIMED_OUT.to_owned()),
        ClientError::Tikv(err) => types.classify(*err),
    };
    PyErr::from_type(ty.bind(py).clone(), message)
}

impl ExceptionTypes {
    fn classify(&self, err: TikvClientError) -> (&Py<PyType>, String) {
        match err {
            TikvClientError::GrpcAPI(status) => self.classify_status(status),
            // Transport-level failures: connection refused, TLS handshake, invalid endpoint URI.
            TikvClientError::Grpc(_) | TikvClientError::Io(_) | TikvClientError::Url(_) => {
                (&self.connection, err.to_string())
            }
            // `tikv-client` swallows per-endpoint transport failures while validating PD
            // endpoints and reports the aggregate as this internal error. The message is
            // prefixed with the source location, so match on the phrase, not equality.
            TikvClientError::InternalError { ref message }
                if message.contains(PD_UNREACHABLE_MESSAGE) =>
            {
                (&self.connection, err.to_string())
            }
            TikvClientError::Channel(_)
            | TikvClientError::Canceled(_)
            | TikvClientError::JoinError(_)
            | TikvClientError::InternalError { .. }
            | TikvClientError::StringError(_)
            | TikvClientError::InvalidSemver(_) => (&self.base, err.to_string()),
            // Region, key, column family and keyspace rejections come from a live server.
            _ => (&self.server, err.to_string()),
        }
    }

    fn classify_status(&self, status: tonic::Status) -> (&Py<PyType>, String) {
        let message = status.to_string();
        match status.code() {
            // tonic reports gRPC deadline expiry as `Cancelled("Timeout expired")`.
            Code::DeadlineExceeded | Code::Cancelled => (&self.timeout, message),
            Code::Unavailable => (&self.connection, message),
            // tonic wraps transport errors as `Unknown` with a "transport error" description.
            Code::Unknown if message.contains("transport error") => (&self.connection, message),
            _ => (&self.server, message),
        }
    }
}

const PD_UNREACHABLE_MESSAGE: &str = "PD cluster failed to respond";
const REQUEST_TIMED_OUT: &str = "the request did not complete within the configured timeout";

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
            f(py);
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
    fn elapsed_timeout_maps_to_timeout_error() {
        python_test(|py| {
            let err = ClientError::Timeout;
            assert_eq!(error_name(py, err), "TiKVTimeoutError");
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

    #[test]
    fn repeated_initialization_returns_the_cached_types() {
        python_test(|py| {
            let first = exception_types(py).expect("exceptions module");
            let fresh = load_exception_types(py).expect("exceptions module");
            for (cached, reloaded) in [
                (&first.base, &fresh.base),
                (&first.timeout, &fresh.timeout),
                (&first.connection, &fresh.connection),
                (&first.server, &fresh.server),
            ] {
                assert!(cached.is(reloaded));
            }
        });
    }

    #[test]
    fn config_error_is_a_tikv_error() {
        python_test(|py| {
            let err = config_error(py, "timeout must be positive");
            assert_eq!(err.get_type(py).name().unwrap(), "TiKVError");
            assert!(err.to_string().contains("timeout must be positive"));
        });
    }

    #[test]
    fn unimportable_exceptions_surface_the_import_error() {
        python_test(|py| {
            // `sys.modules[name] = None` makes `import name` raise `ModuleNotFoundError`.
            let modules = py.import("sys").unwrap().getattr("modules").unwrap();
            let name = "sentry_tikv_nodestore.exceptions";
            let previous = modules.get_item(name).unwrap();
            modules.set_item(name, py.None()).unwrap();
            let result = load_exception_types(py);
            modules.set_item(name, previous).unwrap();

            let err = match result {
                Ok(_) => panic!("import must fail"),
                Err(err) => err,
            };
            assert!(err.is_instance_of::<pyo3::exceptions::PyImportError>(py));
        });
    }
}
