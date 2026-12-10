# Trust and disclosure boundary

BatchCheck is an offline and read-only reviewer. Its statement is scoped to files, the identity and seal supplied by the operator, and the independently provisioned trust root. It cannot independently determine that a local trust file belongs to a real organization or that the accepted receipt really came from an independent control plane.

The implementation uses HMAC with a symmetric 256-bit key. Anyone with that secret can sign receipts. Use a separately trusted signer and a protected verification environment; do not accept files, credentials or keys sent by an untrusted exporter. For wider deployment, consider independently provisioned asymmetric verification, rotation, revocation and freshness checks. An old receipt presented with its old expected seal or a mistaken or compromised issuer may still authenticate. Do not interpret a match as authorization to rerun jobs or proof of no side effect, actual result delivery, or idempotency.

Treat reports as sensitive by default: task IDs, input references and error evidence may appear. Never share source logs, signed receipts, trust roots or real outputs in public issues. Prepare a fresh synthetic minimal example instead. No public place for incident reports has been approved yet.
