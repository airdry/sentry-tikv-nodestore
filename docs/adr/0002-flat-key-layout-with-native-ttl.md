# Use flat keys with native RawKV TTL instead of time-bucketed keys

## Status

accepted

## Context

`sentry-opensearch-nodestore` shards data into daily indices to drop expired data cheaply. In TiKV RawKV, prefixing keys by date would require scanning multiple buckets on every point read (`get`) or batch read (`get_multi`), hurting read latency—the main reason for replacing S3 and OpenSearch.

## Decision

We will store each node under a single flat key (`<key_prefix><node_id>`) and rely on TiKV's native RawKV TTL (`put_with_ttl` / `batch_put_with_ttl`) for retention, making `NodeStorage.cleanup()` a no-op; future manual cleanup commands for nodes older than a cutoff age will scan keys and inspect remaining TTL (`get_key_ttl_secs`) or wipe a prefix via `delete_range`.

## Considered Options

- **Date-prefixed keys (`<prefix><date><node_id>`)**: Rejected because `get` and `get_multi` would need to probe multiple date buckets per lookup.
- **Dual writes (flat data key + secondary time-index key)**: Rejected to avoid 2x write amplification and Raft load on every ingested Sentry event.

## Consequences

- TiKV clusters must run with `storage.enable-ttl = true` (API v1) or API v2 TTL enabled when `default_ttl` is configured.
- Selective age-based manual cleanup (`1h`/`1d`/`7d`) requires scanning keys in the prefix rather than a single O(1) time-range delete.
