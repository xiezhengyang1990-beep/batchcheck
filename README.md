# BatchCheck | Compare two lists of IDs

**5 orders. 5 rows in the shipping file. Only 3 order IDs match.**

Paste two columns from Excel or Google Sheets to find missing, duplicate and extra IDs with line numbers. You can also check saved OpenAI Batch JSONL files. Everything runs in your browser. No uploads, account or API key required.

[**Compare your lists**](https://xiezhengyang1990-beep.github.io/batchcheck/#files) · [Try the OpenAI Batch example](https://xiezhengyang1990-beep.github.io/batchcheck/) · [中文体验](https://xiezhengyang1990-beep.github.io/batchcheck/#zh) · [Give feedback](https://github.com/xiezhengyang1990-beep/batchcheck/issues/new?title=BatchCheck%20browser%20feedback&body=Using%20only%20fictional%20IDs%20%28A%2C%20B%2C%20C%29%2C%20describe%20what%20you%20expected%20and%20what%20you%20saw.%20Please%20do%20not%20post%20real%20files%2C%20IDs%2C%20or%20private%20data.)

[![16-second demo. Order 502 appears on lines 2 and 3. Orders 503 and 505 have no match. ID 506 is extra.](docs/assets/batchcheck-compare.gif)](https://xiezhengyang1990-beep.github.io/batchcheck/#files)

<details>
<summary>Try the five orders in the GIF</summary>

[Open the comparison tool](https://xiezhengyang1990-beep.github.io/batchcheck/#files). Copy one column into each box, without a header. Use unique IDs in the first box. Leave **Errors** empty and click **Compare IDs**.

**Original requests** · order IDs

```text
501
502
503
504
505
```

**Output** · shipping records

```text
504
502
502
506
501
```

Select **Duplicate** to see 502 on lines 2 and 3. **No match** lists 503 and 505. **Extra** shows 506. Check the original records before reshipping. An order missing from this file could still have shipped.

</details>

<details>
<summary>How the built-in OpenAI Batch example works</summary>

[![In this example, B appears twice, X is extra, C has an error, and D and E have no matching record. Click to try it.](docs/assets/batchcheck-browser.svg)](https://xiezhengyang1990-beep.github.io/batchcheck/)

Switch off **Include error file**. Now only 2 IDs match. The file you left out held the only record of C. A match can be an error, and a missing record alone cannot tell you what to retry.

</details>

For offline use, click **Save offline HTML** at the bottom of the page, then open the saved file. [Browser source](web/index.html) · [Tests](web/check.mjs) · [Stable v0.2 for CSV and JSONL logs](#stable-v02)

Feedback is public. Please use fictional IDs and keep real files and reports private.

## OpenAI Batch JSONL · v0.3 technical preview 5

**Which saved requests show up in the results?** Compare your original request JSONL with one or both saved result files (`output` and `error`). Everything runs offline; no API key, account, or Python packages needed.

**Try it with fictional data:** [Download BatchCheck-v0.3-preview.5.pyz](https://github.com/xiezhengyang1990-beep/batchcheck/releases/download/v0.3-preview.5/BatchCheck-v0.3-preview.5.pyz). On Linux with Python 3.12 or 3.13, open a terminal in your download folder and paste the block below. It creates and cleans up its own temporary sample files.

```sh
(
set -eu
sample_dir=$(mktemp -d)
trap 'rm -f "$sample_dir/requests.jsonl" "$sample_dir/output.jsonl" "$sample_dir/error.jsonl"; rmdir "$sample_dir"' EXIT
printf '%s\n' '{"custom_id":"demo-1","method":"POST","url":"/v1/responses","body":{"model":"example-only","input":"Sample"}}' '{"custom_id":"demo-2","method":"POST","url":"/v1/responses","body":{"model":"example-only","input":"Sample"}}' '{"custom_id":"demo-3","method":"POST","url":"/v1/responses","body":{"model":"example-only","input":"Sample"}}' > "$sample_dir/requests.jsonl"
printf '%s\n' '{"custom_id":"demo-1","response":{"status_code":200,"body":{"object":"response","status":"completed"}},"error":null}' > "$sample_dir/output.jsonl"
printf '%s\n' '{"custom_id":"demo-2","response":null,"error":{"code":"batch_expired"}}' > "$sample_dir/error.jsonl"
python3 -I -B ./BatchCheck-v0.3-preview.5.pyz --input "$sample_dir/requests.jsonl" --output "$sample_dir/output.jsonl" --error "$sample_dir/error.jsonl"
)
```

Expect **3 distinct requests, 2 seen, 1 not seen**. One of the two seen requests is in the error file. “Seen” does not mean “succeeded”; “not seen” refers only to the files you supplied.

**Use your own files:** Follow the [Preview 5 release instructions](https://github.com/xiezhengyang1990-beep/batchcheck/releases/tag/v0.3-preview.5). BatchCheck does not verify batch identity or completeness and never reruns requests. The sample above was verified on Linux x86_64; native macOS and Windows were not verified.

<details>
<summary>Preview 4: offline browser demo and earlier instructions</summary>

[Download the offline browser demo](https://github.com/xiezhengyang1990-beep/batchcheck/releases/download/v0.3-preview.4/BatchCheck-P4-offline-demo.html). Open the downloaded file and choose **Show the reconciliation**. It uses only the bundled fictional sample and cannot open your own files.

[Download BatchCheck-v0.3-preview.4.zip](https://github.com/xiezhengyang1990-beep/batchcheck/releases/download/v0.3-preview.4/BatchCheck-v0.3-preview.4.zip). On Linux with Python 3.12 or 3.13, run the fictional example from your download folder without extracting:

```sh
python3 -I -B BatchCheck-v0.3-preview.4.zip
```

Expect **5 distinct requests, 3 seen, 2 not seen**. The example does not open your own files or rerun jobs. Tested on Linux x86_64 with Python 3.12.16 and 3.13.5; macOS and Windows were not tested.

**Use your own files (verified on Linux with Python 3.12 and 3.13):** Extract the ZIP and open its `README.md`. See **Compare saved request IDs (opt-in)** if you have the original request JSONL, or **1. Ordinary export: preview what you have** if you only have result files. Preview 4 cannot open your own saved files on native Windows; it requires Unix safe-file features. Matching IDs does not prove success.

</details>

## Stable v0.2

Compare your request list with your attempt log. Keep visible successes for review, flag missing records, and leave the manual retry-review list empty when the batch has no independent receipt.

**Try the fictional batch** from an empty folder (Git and Python 3.11+, no account or Python packages needed):

```sh
git clone --depth 1 --branch v0.2 https://github.com/xiezhengyang1990-beep/batchcheck.git && python3 -B batchcheck/quickstart.py
```

[Quick tutorial: try the example, then use your own CSVs](docs/quick-tutorial.md)

[Download the v0.2 CSV starter ZIP](https://github.com/xiezhengyang1990-beep/batchcheck/releases/download/v0.2/BatchCheck-v0.2-CSV-starter.zip) (blank templates, a fictional example and expected results).

![Fictional batch: amber has one reported success to keep for review; moss has no attempt record. Without an independent receipt, the batch is on hold and the manual retry-review list is empty.](docs/assets/batchcheck-before-after.png)

---

**BatchCheck does not read raw Apify exports directly.** Convert your requested items and attempt history to one of the two documented formats. You can inspect the resulting rows without a receipt. Formal retry review additionally requires a signed terminal receipt and a trusted root provisioned **independently of those exports**. No account, connector, Internet, download, execution or retry is part of this program.

BatchCheck distinguishes a successful empty result from missing evidence, and safely holds truncated, conflicting, wrong-source or wrong-batch data. Released under the [MIT License](LICENSE).

## Is this for you?
 
Use BatchCheck if you operate batch jobs with locally available request and attempt exports and want a review list of missing items, duplicate or conflicting evidence, and successful rows to preserve. You can do that even if your provider cannot independently sign a terminal receipt. In that case the gate stays HOLD and there are no retry-review entries.
 
Do not use it as a web scraper, a native Apify export reader, a connector, a receipt signer, a proof of delivered work or charges, or an automatic retry tool. It cannot decide whether your workload has side effects or is safe to repeat. Convert source files locally before use; there is no lookup, crawling, or network call.
 
## First run from an empty directory (Python 3.11+, no packages)
 
Extract the source archive, then open a terminal in the extracted folder containing `quickstart.py`:
 
```sh
python3 -B quickstart.py
python3 -B quickstart.py --format jsonl
```
 
Expected: preflight HOLD because one attempt is missing; `amber` has a visible reported success; no terminal receipt; empty retry-review list. In this example, amber had a valid delivered row with an empty technology list. It is not zero rows. This demo creates no signing key or receipt and writes nothing to your working directory. [Detailed walkthrough and copyable inputs](examples/README.md).
 
## Run your own CSVs without a receipt

Stay in the extracted folder. Create a new `first-input` subfolder and save the two small fictional files below as UTF-8. Each block includes the header and both data rows. To use your own evidence, replace the example IDs and rows, and use the same batch and source IDs in both CSVs and in the command. Match the **original requested URL** to a stable ID/reference, not the redirect or hostname.

`first-input/requests.csv`:
```csv
batch_id,source_id,item_id,input_ref
batch-example,source-example,task-empty,ref-empty
batch-example,source-example,task-refused,ref-refused
```

`first-input/attempts.csv`:
```csv
batch_id,source_id,item_id,input_ref,attempt_id,sequence,state,output_count,retry_hint,error_code
batch-example,source-example,task-empty,ref-empty,attempt-empty,1,succeeded,0,,
batch-example,source-example,task-refused,ref-refused,attempt-refused,1,failed,0,no,INVALID_INPUT
```

Use the exact terminal strings `succeeded` and `failed` (not `success` or `failure`). Here the first row is a successful attempt with explicitly zero delivered outputs, distinct from a task that returned one row with an empty list. In the second row, `no` is an explicit refusal to retry. A blank `retry_hint` does not mean `no` and never implies `yes`. Leave it empty on the successful row; for a failure it means the decision is unspecified until you have evidence. For a supported transient `yes`, the recognized codes are `TEMP_UNAVAILABLE` and `WORKER_TERMINATED`; only an independently verified terminal receipt and eligible evidence can put a task into **manual** retry review.

```sh
python3 -B preflight.py --format csv --batch batch-example --source source-example --manifest first-input/requests.csv --attempts first-input/attempts.csv --text
python3 -B batchcheck.py --format csv --batch batch-example --source source-example --seal example-unverified --manifest first-input/requests.csv --attempts first-input/attempts.csv
```

There is deliberately no `--receipt` or `--trust-root` here. The example seal text is a required CLI parameter, not a trusted receipt. The first command should print `READY_FOR_ATTESTATION`; it checks fields only. The second command **runs and prints JSON to the terminal, then exits 2**: `receipt_gate.status` is `HOLD`, `observations.visible_successful_attempts` shows `task-empty` (declared output count 0), and `retry_review_items` is `[]`. Exit 2 doesn't mean the program failed to run. Read the observation results; don't retry. If you do not know a seal for your own data, run preflight without a seal.

## Preflight your own files without approval credentials
 
```sh
python3 -B preflight.py --format csv \
  --batch EXPECTED_BATCH_ID --source EXPECTED_SOURCE_ID \
  --manifest REQUESTS.csv --attempts ATTEMPTS.csv --text
```
 
Use `--format jsonl` for the documented nested variant; omit `--text` for JSON. You may add `--request-map` (CSV with exact `request_url,item_id,input_ref`) and optionally `--requested-urls` (CSV with the original `request_url` column) to verify the private map against both normalized ID/reference pairs and the original URL list. Do not substitute a redirected URL, domain or normalized query. It compares the exact URL **list** (including duplicates) and does not fetch anything. The list has no task IDs and cannot prove each URL actually belongs to the ID you entered, even when both lists match. Verify each URL → item ID using independent original evidence. A conflicting URL or unreadable sidecar clears related retention hints; if the affected item cannot be identified, preflight withholds the hints for all dependent items. If you don't have a URL map, preflight checks item IDs and input references only.
 
Preflight names failing fields and flags missing or duplicate IDs, orphan records, ambiguous attempts and mismatched references. Blank or unknown retry_hint is not an explicit no, and blank delivered count is not zero. `READY_FOR_ATTESTATION` means the input fields line up for the modeled contract, **not** that the batch finished, that evidence is authenticated or that an item is safe to retry. Preflight has no receipt/key/signing options and cannot produce retry-review entries.
 
## Reading the two report lanes (v0.2)
 
- `observations`: describes supplied rows, whether or not the independent receipt gate passed. A visible successful attempt is a reported row that matches the exact requested ID and reference without ambiguity. Preserve it for review. An unverified export doesn't prove delivery; a missing row doesn't prove the job never ran; duplicate identical snapshots don't count as extra attempts. If source/batch identity cannot be read consistently, observations are unavailable rather than mixed. The top-level decision is not inferred from the observation lane.
- `receipt_gate` and `retry_review_items`: the independent terminal-attestation gate remains separate. HOLD keeps the formal list empty; VERIFIED means only that the presented envelope and facts match the independently provisioned trust for that expected batch. Even then, an eligible `RETRY_REVIEW` is only for human review, never permission to execute. Receipt schema 3, CLI arguments, exit codes, `items` and the formal v0.1 fields retain their meanings; additive fields use `report_version: "0.2"`. Consumers should tolerate additive fields.
 
## Optional verified-scope synthetic demo (still no operational permission)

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
