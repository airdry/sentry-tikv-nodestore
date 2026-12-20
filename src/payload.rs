use pyo3::prelude::*;

use crate::error::ClientError;
use crate::raw_client::detached;

/// Payloads are stored with a 1-byte format header so the compression choice
/// made at write time is self-describing at read time.
pub(crate) const FORMAT_RAW: u8 = 0x00;
pub(crate) const FORMAT_ZSTD: u8 = 0x01;
/// Largest stored payload accepted for a single TiKV write. TiKV replicates
/// every write through Raft, whose default entry limit is 8 MiB; the guard
/// keeps a safety margin below it and rejects oversized payloads before any
/// network I/O happens.
pub(crate) const MAX_STORED_PAYLOAD_BYTES: usize = 6 * 1024 * 1024;
/// zstd's default compression level: the sweet spot between ratio and speed.
const ZSTD_COMPRESSION_LEVEL: i32 = 3;

/// Compresses `data` into a self-describing stored payload.
///
/// The result is `0x01` followed by the zstd stream when that is strictly
/// smaller than the raw bytes, and `0x00` followed by the raw bytes otherwise.
/// Returns an error when the stored payload would exceed
/// [`MAX_STORED_PAYLOAD_BYTES`].
pub(crate) fn compress(data: &[u8]) -> Result<Vec<u8>, String> {
    let compressed = zstd::stream::encode_all(std::io::Cursor::new(data), ZSTD_COMPRESSION_LEVEL)
        .map_err(|err| format!("zstd compression failed: {err}"))?;
    let (format, body) = if compressed.len() < data.len() {
        (FORMAT_ZSTD, compressed)
    } else {
        (FORMAT_RAW, data.to_vec())
    };
    let mut stored = Vec::with_capacity(1 + body.len());
    stored.push(format);
    stored.extend_from_slice(&body);
    if stored.len() > MAX_STORED_PAYLOAD_BYTES {
        return Err(format!(
            "payload of {} bytes compresses to {} bytes, exceeding the safe Raft \
             threshold of {} bytes; refusing to write it to TiKV",
            data.len(),
            stored.len(),
            MAX_STORED_PAYLOAD_BYTES
        ));
    }
    Ok(stored)
}

/// Restores the original bytes of a stored payload written by [`compress`].
pub(crate) fn decompress(stored: &[u8]) -> Result<Vec<u8>, String> {
    let Some((&format, body)) = stored.split_first() else {
        return Err("stored payload is empty: the 1-byte format header is missing".to_owned());
    };
    match format {
        FORMAT_RAW => Ok(body.to_vec()),
        FORMAT_ZSTD => zstd::stream::decode_all(std::io::Cursor::new(body))
            .map_err(|err| format!("stored payload is corrupt: zstd decompression failed: {err}")),
        other => Err(format!(
            "unknown payload format header 0x{other:02X}: expected 0x00 (raw) or 0x01 (zstd)"
        )),
    }
}

/// Compresses a node payload for storage in TiKV, releasing the GIL.
///
/// Raises `TiKVError` when the stored payload would exceed the safe Raft
/// threshold; nothing is written to TiKV in that case.
#[pyfunction]
pub(crate) fn compress_payload(py: Python<'_>, data: Vec<u8>) -> PyResult<Vec<u8>> {
    detached(py, || compress(&data).map_err(ClientError::Runtime))
}

/// Restores the original node bytes of a payload stored in TiKV, releasing the GIL.
///
/// Raises `TiKVError` for an unknown format header, a missing header or a
/// corrupt zstd stream; a corrupt payload never decodes to silent garbage.
#[pyfunction]
pub(crate) fn decompress_payload(py: Python<'_>, stored: Vec<u8>) -> PyResult<Vec<u8>> {
    detached(py, || decompress(&stored).map_err(ClientError::Runtime))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Deterministic high-entropy bytes (splitmix64): zstd cannot meaningfully
    /// shrink them, so a buffer filled by this function behaves like incompressible data.
    fn incompressible(len: usize) -> Vec<u8> {
        let mix = |mut z: u64| {
            z = z.wrapping_add(0x9E37_79B9_7F4A_7C15);
            z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
            z ^ (z >> 31)
        };
        (0..len as u64).map(mix).map(|z| z as u8).collect()
    }

    /// A compressible buffer: a repeating pattern zstd shrinks by orders of magnitude.
    fn compressible(len: usize) -> Vec<u8> {
        b"sentry".repeat(1 + len / 6)
    }

    #[test]
    fn roundtrips_through_both_formats() {
        for data in [
            b"".to_vec(),
            b"{\"message\": \"hello world\"}".to_vec(),
            compressible(64 * 1024),
            incompressible(64 * 1024),
        ] {
            let stored = compress(&data).expect("compression succeeds");
            assert_eq!(decompress(&stored).expect("decompression succeeds"), data);
        }
    }

    #[test]
    fn compressible_data_is_stored_zstd_and_shrinks() {
        let data = compressible(64 * 1024);
        let stored = compress(&data).expect("compression succeeds");
        assert_eq!(stored[0], FORMAT_ZSTD);
        assert!(stored.len() < data.len());
    }

    #[test]
    fn tiny_data_is_stored_raw_because_zstd_expands_it() {
        let stored = compress(b"ab").expect("compression succeeds");
        assert_eq!(stored, [FORMAT_RAW, b'a', b'b']);
    }

    #[test]
    fn empty_data_is_stored_raw() {
        assert_eq!(compress(b"").expect("compression succeeds"), [FORMAT_RAW]);
    }

    #[test]
    fn large_compressible_data_stays_within_the_raft_threshold() {
        let data = compressible(8 * 1024 * 1024);
        let stored = compress(&data).expect("compression succeeds");
        assert_eq!(stored[0], FORMAT_ZSTD);
        assert!(stored.len() <= MAX_STORED_PAYLOAD_BYTES);
    }

    #[test]
    fn oversized_incompressible_data_is_rejected() {
        // 12 MiB of incompressible data: even a generous compression ratio
        // cannot bring the stored payload under the 6 MiB threshold.
        let data = incompressible(12 * 1024 * 1024);
        let err = compress(&data).expect_err("oversized payload is rejected");
        assert!(err.contains("safe Raft threshold"), "{err}");
    }

    #[test]
    fn decompress_rejects_an_empty_payload() {
        let err = decompress(&[]).expect_err("empty payload is rejected");
        assert!(err.contains("format header is missing"), "{err}");
    }

    #[test]
    fn decompress_rejects_an_unknown_header() {
        let err = decompress(&[0x02, 0x00]).expect_err("unknown header is rejected");
        assert!(err.contains("unknown payload format header 0x02"), "{err}");
    }

    #[test]
    fn decompress_rejects_a_corrupt_zstd_stream() {
        let err = decompress(&[FORMAT_ZSTD, 0x00, 0x01, 0x02]).expect_err("corrupt stream");
        assert!(err.contains("zstd decompression failed"), "{err}");
    }
}
