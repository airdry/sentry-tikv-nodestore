# Sentry TiKV NodeStore

Key-value storage plugin that persists Sentry event payloads and subkeys in a TiKV cluster via a native RawKV client.

## Language

**Node**:
An event payload bundle stored in nodestore and addressed by a unique `node_id`.
_Avoid_: Document, row, blob

**Node ID**:
The unique string identifier passed by Sentry to read, write, or delete a node.
_Avoid_: Doc ID, event key

**Subkey**:
A named payload snapshot stored alongside the main node value under the same `node_id` (used by Sentry features such as reprocessing).
_Avoid_: Field, nested key

**Payload**:
The serialized byte representation of a node and its subkeys stored under a key.
_Avoid_: Value blob, body

**RawKV**:
TiKV's non-transactional key-value API operating directly on byte keys and values without distributed transactions.
_Avoid_: TxnKV, SQL

**Key Prefix**:
An optional byte namespace prepended to every `node_id` to isolate tenants or environments sharing one TiKV cluster.
_Avoid_: Bucket, folder, index prefix

**Keyspace**:
TiKV API v2 logical namespace separating isolated key-value datasets inside a shared cluster.
_Avoid_: Tenant ID, database name

**Retention**:
The lifetime policy governing how long stored nodes remain readable before automatic expiry or manual cleanup of nodes older than a cutoff age.
_Avoid_: Purge window, aging

**Storage operation metric**:
The `storage.<operation>.*` series (latency, size, compression_ratio, throughput, inverse_throughput) a nodestore round-trip records under Sentry's `measure_storage_operation`, tagged with `usecase` and `compression`.
_Avoid_: Timing metric, size histogram

**Nodestore error counter**:
The `nodestore.tikv.error` and `nodestore.tikv.timeout` counters incremented when a storage round-trip fails, tagged with the NodeStorage-level operation.
_Avoid_: Failure metric, alert counter
