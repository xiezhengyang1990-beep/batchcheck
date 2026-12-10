# BatchCheck | offline batch reconciliation

**BatchCheck does not read raw Apify exports directly.** Convert your requested items and attempt history to one of the two documented formats, then obtain a signed terminal receipt and provision a trusted root **independently of those exports**. No account, connector, Internet, download, execution or retry is part of this program.

BatchCheck distinguishes a successful empty result from missing evidence, and safely holds truncated, conflicting, wrong-source or wrong-batch data. Released under the [MIT License](LICENSE).

## Synthetic demo (Python 3.11+, no dependencies)

```sh
python3 -B demo.py --format csv
python3 -B demo.py --format jsonl
python3 -B tests/test_gate.py
```

The demo creates an ephemeral test root and output files in a private temporary directory, removes them when finished, prints `DEMO/SYNTHETIC` and has no production-use option. It prints only demonstration labels, with an empty retry-review list. The formal entry point rejects DEMO trust or receipts, and independently blocks the known old sample key by its bytes' fingerprint regardless of filename or a rewritten trust label. There is no bundled fixed demo key.

## Formal local check

```sh
python3 -B batchcheck.py --format csv \
  --batch EXPECTED_BATCH_ID --source EXPECTED_SOURCE_ID --seal EXPECTED_CURRENT_SEAL_ID \
  --manifest PATH_TO_CONVERTED_MANIFEST --attempts PATH_TO_CONVERTED_ATTEMPTS \
  --receipt PATH_TO_INDEPENDENT_RECEIPT --trust-root SEPARATELY_PROVISIONED_ROOT
```

Use only independently confirmed identities and a current seal. Exit 2 with HOLD is an unmet evidence requirement; a malformed command also does not clear any item. Exit 0 means evidence was accepted, not that all items are complete. Every result is review-only, and the program never retries or executes anything. `RETRY_REVIEW` means “inspect before deciding,” not authorization. Do not use stdout as a queue to trigger retries. The CLI denies legacy raw trust files, self-provisioned DEMO roots, missing/unknown identities, and absent or conflicting attestations.

## Input formats and receipt

- **Flat CSV**: request header `batch_id,source_id,item_id,input_ref`. Attempt header adds `attempt_id,sequence,state,output_count,retry_hint,error_code`, with contiguous positive attempt sequences. Each row identifies its source and batch. A known success with explicit count zero is complete-empty.
- **Grouped JSONL**: a request line contains `queue{run_id,producer,label}` and `tasks[]`; a log line contains `context{run,engine}`, `job` and a `timeline[]`. This shape is nested and not column-renamed CSV. See [synthetic example guide](examples/README.md).
- **Trust root**: a separate protected JSON file with schema 1, `scope` set to `OPERATOR`, `key_id` and `secret_hex` (32 bytes in lowercase hex). Provide this file via a secure path from a separate trusted process. Never source it from the same location or message as an export or receipt; never put it in a repository, shared archive, CI log, or report.
- **Receipt**: schema 3 signed over compact UTF-8 JSON with sorted keys; `key_id` and OPERATOR scope match the provisioned root. The receipt binds the source, batch, current seal, closure, both raw export hashes, separately known row counts, and each job's last attempt ID, sequence, terminal state, and count. The exporter cannot attest its own completeness by recomputing a hash. Missing or contradictory evidence remains HOLD. See [security and reporting boundaries](SECURITY.md).

## What verification does not prove

A matching HMAC proves only that bytes authenticate under the supplied key. It does **not** prove who controlled the key, that the signer was independent, that the accepted receipt was the newest, that the expected business results actually exist, that no charges or other side effects occurred, or that retry is safe or idempotent. Reusing the old seal could accept an old receipt; this offline tool cannot ask the issuer about rotation, revocation or newer reports. Verify the current seal out of band and use a separate trusted controller. Always inspect real effects before making a retry decision.

Reports can contain private task IDs, input references and error details. **Do not paste raw reports or exports into public issues.** Use a new minimal synthetic reproduction.
