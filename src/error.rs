use pyo3::exceptions::PyException;
use pyo3::prelude::*;
use tikv_client::Error as TikvClientError;
use tonic::Code;

/// Base class for every error raised by the TiKV client.
#[pyclass(extends = PyException, subclass, module = "sentry_tikv_nodestore._native")]
#[derive(Debug, Clone)]
pub struct TiKVError;

/// A request did not complete within the configured timeout.
#[pyclass(extends = TiKVError, module = "sentry_tikv_nodestore._native")]
#[derive(Debug, Clone)]
pub struct TiKVTimeoutError;

/// A PD or TiKV endpoint could not be reached over the network.
#[pyclass(extends = TiKVError, module = "sentry_tikv_nodestore._native")]
#[derive(Debug, Clone)]
pub struct TiKVConnectionError;

/// TiKV or PD rejected a request that was delivered successfully.
#[pyclass(extends = TiKVError, module = "sentry_tikv_nodestore._native")]
#[derive(Debug, Clone)]
pub struct TiKVServerError;

pub(crate) fn register(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<TiKVError>()?;
    m.add_class::<TiKVTimeoutError>()?;
    m.add_class::<TiKVConnectionError>()?;
    m.add_class::<TiKVServerError>()?;
    Ok(())
}

pub(crate) fn config_error(message: impl Into<String>) -> PyErr {
    PyErr::new::<TiKVError, _>(message.into())
}

pub(crate) fn internal_error(message: impl Into<String>) -> PyErr {
    PyErr::new::<TiKVError, _>(message.into())
}

/// Maps a `tikv-client` error to the typed Python exception hierarchy.
pub(crate) fn map_error(err: TikvClientError) -> PyErr {
    match err {
        TikvClientError::GrpcAPI(status) => map_status(status),
        // Transport-level failures: connection refused, TLS handshake, invalid endpoint URI.
        TikvClientError::Grpc(_)
        | TikvClientError::Io(_)
        | TikvClientError::Url(_)
        // `tikv-client` swallows per-endpoint transport failures while validating PD
        // endpoints and reports the aggregate as this internal error.
        | TikvClientError::InternalError { ref message } if message == PD_UNREACHABLE_MESSAGE => {
            PyErr::new::<TiKVConnectionError, _>(err.to_string())
        }
        TikvClientError::Channel(_)
        | TikvClientError::Canceled(_)
        | TikvClientError::JoinError(_)
        | TikvClientError::InternalError { .. }
        | TikvClientError::StringError(_)
        | TikvClientError::InvalidSemver(_) => PyErr::new::<TiKVError, _>(err.to_string()),
        // Region, key, column family and keyspace rejections come from a live server.
        _ => PyErr::new::<TiKVServerError, _>(err.to_string()),
    }
}

const PD_UNREACHABLE_MESSAGE: &str = "PD cluster failed to respond";

fn map_status(status: tonic::Status) -> PyErr {
    let message = status.to_string();
    match status.code() {
        // tonic reports gRPC deadline expiry as `Cancelled("Timeout expired")`.
        Code::DeadlineExceeded | Code::Cancelled => PyErr::new::<TiKVTimeoutError, _>(message),
        Code::Unavailable => PyErr::new::<TiKVConnectionError, _>(message),
        // tonic wraps transport errors as `Unknown` with a "transport error" description.
        Code::Unknown if message.contains("transport error") => {
            PyErr::new::<TiKVConnectionError, _>(message)
        }
        _ => PyErr::new::<TiKVServerError, _>(message),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn python_error_kind(err: TikvClientError) -> String {
        Python::attach(|py| {
            let py_err = map_error(err);
            py_err.get_type(py).name().unwrap().to_string()
        })
    }

    #[test]
    fn deadline_exceeded_maps_to_timeout() {
        let err = TikvClientError::GrpcAPI(tonic::Status::deadline_exceeded("slow"));
        assert_eq!(python_error_kind(err), "TiKVTimeoutError");
    }

    #[test]
    fn tonic_timeout_expiry_maps_to_timeout() {
        let err = TikvClientError::GrpcAPI(tonic::Status::cancelled("Timeout expired"));
        assert_eq!(python_error_kind(err), "TiKVTimeoutError");
    }

    #[test]
    fn unavailable_maps_to_connection_error() {
        let err = TikvClientError::GrpcAPI(tonic::Status::unavailable("down"));
        assert_eq!(python_error_kind(err), "TiKVConnectionError");
    }

    #[test]
    fn transport_error_status_maps_to_connection_error() {
        let err = TikvClientError::GrpcAPI(tonic::Status::unknown("transport error"));
        assert_eq!(python_error_kind(err), "TiKVConnectionError");
    }

    #[test]
    fn unreachable_pd_cluster_maps_to_connection_error() {
        let err = TikvClientError::InternalError {
            message: PD_UNREACHABLE_MESSAGE.to_owned(),
        };
        assert_eq!(python_error_kind(err), "TiKVConnectionError");
    }

    #[test]
    fn other_internal_errors_map_to_base_error() {
        let err = TikvClientError::InternalError {
            message: "duplicated PD endpoint".to_owned(),
        };
        assert_eq!(python_error_kind(err), "TiKVError");
    }

    #[test]
    fn server_rejections_map_to_server_error() {
        let err = TikvClientError::GrpcAPI(tonic::Status::permission_denied("nope"));
        assert_eq!(python_error_kind(err), "TiKVServerError");
    }

    #[test]
    fn keyspace_not_found_maps_to_server_error() {
        let err = TikvClientError::KeyspaceNotFound("missing".to_owned());
        assert_eq!(python_error_kind(err), "TiKVServerError");
    }

    #[test]
    fn io_error_maps_to_connection_error() {
        let err = TikvClientError::Io(std::io::Error::other("socket closed"));
        assert_eq!(python_error_kind(err), "TiKVConnectionError");
    }

    #[test]
    fn error_hierarchy_is_registered() {
        Python::attach(|py| {
            let m = py.import("sentry_tikv_nodestore._native").unwrap();
            for name in ["TiKVError", "TiKVTimeoutError", "TiKVConnectionError", "TiKVServerError"] {
                assert!(m.hasattr(name).unwrap(), "{name} is missing");
            }
        });
    }
}
