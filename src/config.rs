use std::fmt;
use std::path::PathBuf;
use std::time::Duration;

use tikv_client::Config;

pub(crate) const DEFAULT_TIMEOUT: Duration = Duration::from_secs(10);
pub(crate) const DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE: usize = 32 * 1024 * 1024;
/// Upper bound for `timeout` in seconds. `Duration` holds at most 2^64 - 1
/// whole seconds, and the largest f64 below 2^64 is 2^64 - 2048; anything
/// larger overflows `Duration::try_from_secs_f64`.
const MAX_TIMEOUT: f64 = 18_446_744_073_709_549_568.0;

/// Validated connection options for a [`crate::raw_client::RawClient`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct RawClientConfig {
    pub pd_endpoints: Vec<String>,
    pub timeout: Duration,
    pub grpc_max_decoding_message_size: usize,
    pub ca_path: Option<PathBuf>,
    pub cert_path: Option<PathBuf>,
    pub key_path: Option<PathBuf>,
    pub keyspace: Option<String>,
}

#[derive(Debug, PartialEq)]
pub(crate) enum ConfigError {
    EmptyPdEndpoints,
    EmptyPdEndpoint,
    MalformedPdEndpoint(String),
    DuplicatePdEndpoint(String),
    NonPositiveTimeout(f64),
    TimeoutOutOfRange(f64),
    ZeroGrpcMaxDecodingMessageSize,
    IncompleteMTls { missing: &'static str },
    UnreadableCertFile { name: &'static str, path: PathBuf },
    EmptyKeyspace,
}

impl fmt::Display for ConfigError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::EmptyPdEndpoints => write!(f, "at least one PD endpoint is required"),
            Self::EmptyPdEndpoint => write!(f, "PD endpoints must be non-empty strings"),
            Self::MalformedPdEndpoint(endpoint) => write!(
                f,
                "PD endpoint {endpoint:?} must be a host:port pair with a port between 1 and 65535"
            ),
            Self::DuplicatePdEndpoint(endpoint) => {
                write!(f, "duplicated PD endpoint {endpoint}")
            }
            Self::NonPositiveTimeout(timeout) => {
                write!(
                    f,
                    "timeout must be a positive number of seconds, got {timeout}"
                )
            }
            Self::TimeoutOutOfRange(timeout) => write!(
                f,
                "timeout must not exceed {MAX_TIMEOUT} seconds, got {timeout}"
            ),
            Self::ZeroGrpcMaxDecodingMessageSize => {
                write!(
                    f,
                    "grpc_max_decoding_message_size must be greater than zero"
                )
            }
            Self::IncompleteMTls { missing } => write!(
                f,
                "mTLS requires ca_path, cert_path and key_path; missing {missing}"
            ),
            Self::UnreadableCertFile { name, path } => {
                write!(f, "{name} is not a readable file: {}", path.display())
            }
            Self::EmptyKeyspace => write!(f, "keyspace must be a non-empty string"),
        }
    }
}

/// Whether `endpoint` is a bare `host:port` pair with a valid port.
///
/// `tikv-client` prefixes the scheme itself, so a scheme in the endpoint would
/// produce `http://http://...`; the host is left to the resolver. An IPv6
/// literal must be bracketed, as in `[::1]:2379`.
fn is_host_port(endpoint: &str) -> bool {
    let (host, port) = if let Some(rest) = endpoint.strip_prefix('[') {
        let Some((host, rest)) = rest.split_once(']') else {
            return false;
        };
        let Some(port) = rest.strip_prefix(':') else {
            return false;
        };
        (host, port)
    } else {
        match endpoint.split_once(':') {
            Some(pair) => pair,
            None => return false,
        }
    };
    if host.is_empty() || host.contains(['/', ' ']) {
        return false;
    }
    match port.parse::<u16>() {
        Ok(port) => port != 0,
        Err(_) => false,
    }
}

impl RawClientConfig {
    pub(crate) fn new(
        pd_endpoints: Vec<String>,
        timeout: Option<f64>,
        grpc_max_decoding_message_size: Option<usize>,
        ca_path: Option<PathBuf>,
        cert_path: Option<PathBuf>,
        key_path: Option<PathBuf>,
        keyspace: Option<String>,
    ) -> Result<Self, ConfigError> {
        if pd_endpoints.is_empty() {
            return Err(ConfigError::EmptyPdEndpoints);
        }
        if pd_endpoints.iter().any(|endpoint| endpoint.is_empty()) {
            return Err(ConfigError::EmptyPdEndpoint);
        }
        if let Some(malformed) = pd_endpoints.iter().find(|endpoint| !is_host_port(endpoint)) {
            return Err(ConfigError::MalformedPdEndpoint(malformed.clone()));
        }
        let mut unique = std::collections::HashSet::new();
        if let Some(duplicate) = pd_endpoints
            .iter()
            .find(|endpoint| !unique.insert(endpoint.as_str()))
        {
            return Err(ConfigError::DuplicatePdEndpoint(duplicate.clone()));
        }

        let timeout = timeout.unwrap_or_else(|| DEFAULT_TIMEOUT.as_secs_f64());
        if !timeout.is_finite() || timeout <= 0.0 {
            return Err(ConfigError::NonPositiveTimeout(timeout));
        }
        if timeout > MAX_TIMEOUT {
            return Err(ConfigError::TimeoutOutOfRange(timeout));
        }

        let grpc_max_decoding_message_size =
            grpc_max_decoding_message_size.unwrap_or(DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE);
        if grpc_max_decoding_message_size == 0 {
            return Err(ConfigError::ZeroGrpcMaxDecodingMessageSize);
        }

        let tls_paths = [
            ("ca_path", ca_path.as_ref()),
            ("cert_path", cert_path.as_ref()),
            ("key_path", key_path.as_ref()),
        ];
        let tls_present = tls_paths.iter().filter(|(_, path)| path.is_some()).count();
        if tls_present != 0 && tls_present != tls_paths.len() {
            let missing = tls_paths
                .iter()
                .find_map(|(name, path)| path.is_none().then_some(*name))
                .expect("a partial mTLS configuration has a missing path");
            return Err(ConfigError::IncompleteMTls { missing });
        }
        for (name, path) in tls_paths {
            if let Some(path) = path {
                if !path.is_file() {
                    return Err(ConfigError::UnreadableCertFile {
                        name,
                        path: path.clone(),
                    });
                }
            }
        }

        if keyspace
            .as_ref()
            .is_some_and(|keyspace| keyspace.is_empty())
        {
            return Err(ConfigError::EmptyKeyspace);
        }

        Ok(Self {
            pd_endpoints,
            // Cannot fail: `timeout` is finite, positive and at most `MAX_TIMEOUT`.
            timeout: Duration::try_from_secs_f64(timeout)
                .expect("timeout was validated to fit in a Duration"),
            grpc_max_decoding_message_size,
            ca_path,
            cert_path,
            key_path,
            keyspace,
        })
    }

    pub(crate) fn to_tikv_config(&self) -> Config {
        let mut config = Config::default()
            .with_timeout(self.timeout)
            .with_grpc_max_decoding_message_size(self.grpc_max_decoding_message_size);
        if let (Some(ca), Some(cert), Some(key)) = (
            self.ca_path.as_ref(),
            self.cert_path.as_ref(),
            self.key_path.as_ref(),
        ) {
            config = config.with_security(ca, cert, key);
        }
        if let Some(keyspace) = &self.keyspace {
            config = config.with_keyspace(keyspace);
        }
        config
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(
        pd_endpoints: &[&str],
        timeout: Option<f64>,
        grpc_max_decoding_message_size: Option<usize>,
        ca_path: Option<PathBuf>,
        cert_path: Option<PathBuf>,
        key_path: Option<PathBuf>,
        keyspace: Option<String>,
    ) -> Result<RawClientConfig, ConfigError> {
        RawClientConfig::new(
            pd_endpoints
                .iter()
                .map(|endpoint| (*endpoint).to_owned())
                .collect(),
            timeout,
            grpc_max_decoding_message_size,
            ca_path,
            cert_path,
            key_path,
            keyspace,
        )
    }

    fn valid() -> Result<RawClientConfig, ConfigError> {
        config(&["127.0.0.1:2379"], None, None, None, None, None, None)
    }

    #[test]
    fn defaults_are_applied() {
        let cfg = valid().expect("valid config");
        assert_eq!(cfg.timeout, DEFAULT_TIMEOUT);
        assert_eq!(
            cfg.grpc_max_decoding_message_size,
            DEFAULT_GRPC_MAX_DECODING_MESSAGE_SIZE
        );
        assert_eq!(cfg.keyspace, None);
    }

    #[test]
    fn empty_pd_endpoints_are_rejected() {
        assert_eq!(
            config(&[], None, None, None, None, None, None),
            Err(ConfigError::EmptyPdEndpoints)
        );
    }

    #[test]
    fn empty_pd_endpoint_is_rejected() {
        assert_eq!(
            config(&["127.0.0.1:2379", ""], None, None, None, None, None, None),
            Err(ConfigError::EmptyPdEndpoint)
        );
    }

    #[test]
    fn duplicated_pd_endpoint_is_rejected() {
        assert_eq!(
            config(
                &["127.0.0.1:2379", "127.0.0.1:2379"],
                None,
                None,
                None,
                None,
                None,
                None
            ),
            Err(ConfigError::DuplicatePdEndpoint(
                "127.0.0.1:2379".to_owned()
            ))
        );
    }

    #[test]
    fn non_positive_timeout_is_rejected() {
        for timeout in [0.0, -1.0, f64::INFINITY] {
            assert_eq!(
                config(
                    &["127.0.0.1:2379"],
                    Some(timeout),
                    None,
                    None,
                    None,
                    None,
                    None
                ),
                Err(ConfigError::NonPositiveTimeout(timeout))
            );
        }
        // NaN is not equal to itself, so the NaN case asserts on the variant.
        assert!(matches!(
            config(
                &["127.0.0.1:2379"],
                Some(f64::NAN),
                None,
                None,
                None,
                None,
                None
            ),
            Err(ConfigError::NonPositiveTimeout(t)) if t.is_nan()
        ));
    }

    #[test]
    fn malformed_pd_endpoints_are_rejected() {
        for endpoint in [
            "pd",
            "pd:2379:1",
            "http://pd:2379",
            "pd:0",
            "pd:99999",
            "pd:abc",
            " pd:2379",
            "::1:2379",
            "[::1]2379",
        ] {
            assert_eq!(
                config(&[endpoint], None, None, None, None, None, None),
                Err(ConfigError::MalformedPdEndpoint(endpoint.to_owned())),
                "{endpoint}"
            );
        }
    }

    #[test]
    fn host_port_pd_endpoints_are_accepted() {
        for endpoint in ["127.0.0.1:2379", "pd.example:2379", "pd-1:1", "[::1]:2379"] {
            assert!(
                config(&[endpoint], None, None, None, None, None, None).is_ok(),
                "{endpoint}"
            );
        }
    }

    #[test]
    fn out_of_range_timeout_is_rejected() {
        for timeout in [1e20, f64::MAX] {
            assert_eq!(
                config(
                    &["127.0.0.1:2379"],
                    Some(timeout),
                    None,
                    None,
                    None,
                    None,
                    None
                ),
                Err(ConfigError::TimeoutOutOfRange(timeout))
            );
        }
    }

    #[test]
    fn largest_representable_timeout_is_accepted() {
        let cfg = config(
            &["127.0.0.1:2379"],
            Some(MAX_TIMEOUT),
            None,
            None,
            None,
            None,
            None,
        )
        .expect("valid config");
        // The largest f64 below 2^64 is 2^64 - 2^11, the biggest value `Duration` holds.
        assert_eq!(cfg.timeout.as_secs(), u64::MAX - 2047);
        assert_eq!(cfg.timeout.subsec_nanos(), 0);
        // The next f64 is 2^64 itself, which no `Duration` can represent.
        assert_eq!(
            config(
                &["127.0.0.1:2379"],
                Some(f64::from_bits(MAX_TIMEOUT.to_bits() + 1)),
                None,
                None,
                None,
                None,
                None
            ),
            Err(ConfigError::TimeoutOutOfRange(2.0_f64.powi(64)))
        );
    }

    #[test]
    fn zero_grpc_message_size_is_rejected() {
        assert_eq!(
            config(&["127.0.0.1:2379"], None, Some(0), None, None, None, None),
            Err(ConfigError::ZeroGrpcMaxDecodingMessageSize)
        );
    }

    #[test]
    fn partial_mtls_is_rejected() {
        let ca = PathBuf::from("ca.pem");
        assert_eq!(
            config(&["127.0.0.1:2379"], None, None, Some(ca), None, None, None),
            Err(ConfigError::IncompleteMTls {
                missing: "cert_path"
            })
        );
    }

    #[test]
    fn missing_cert_file_is_rejected() {
        let path = PathBuf::from("does-not-exist.pem");
        assert_eq!(
            config(
                &["127.0.0.1:2379"],
                None,
                None,
                Some(path.clone()),
                Some(path.clone()),
                Some(path.clone()),
                None
            ),
            Err(ConfigError::UnreadableCertFile {
                name: "ca_path",
                path
            })
        );
    }

    #[test]
    fn complete_mtls_triple_is_accepted() {
        let dir = tempfile::tempdir().expect("temp dir");
        let cert = |name: &str| {
            let path = dir.path().join(name);
            std::fs::write(&path, b"pem").expect("cert file");
            path
        };
        let cfg = config(
            &["127.0.0.1:2379"],
            None,
            None,
            Some(cert("ca.pem")),
            Some(cert("cert.pem")),
            Some(cert("key.pem")),
            None,
        )
        .expect("valid config");
        let tikv = cfg.to_tikv_config();
        assert_eq!(
            tikv.ca_path.as_deref(),
            Some(dir.path().join("ca.pem").as_path())
        );
        assert_eq!(
            tikv.cert_path.as_deref(),
            Some(dir.path().join("cert.pem").as_path())
        );
        assert_eq!(
            tikv.key_path.as_deref(),
            Some(dir.path().join("key.pem").as_path())
        );
    }

    #[test]
    fn empty_keyspace_is_rejected() {
        assert_eq!(
            config(
                &["127.0.0.1:2379"],
                None,
                None,
                None,
                None,
                None,
                Some(String::new())
            ),
            Err(ConfigError::EmptyKeyspace)
        );
    }

    #[test]
    fn tikv_config_mirrors_options() {
        let cfg = config(
            &["127.0.0.1:2379"],
            Some(2.5),
            Some(1024),
            None,
            None,
            None,
            Some("KEYSPACE".to_owned()),
        )
        .expect("valid config");
        let tikv = cfg.to_tikv_config();
        assert_eq!(tikv.timeout, Duration::from_secs_f64(2.5));
        assert_eq!(tikv.grpc_max_decoding_message_size, 1024);
        assert_eq!(tikv.keyspace.as_deref(), Some("KEYSPACE"));
        assert!(tikv.ca_path.is_none());
    }
}
