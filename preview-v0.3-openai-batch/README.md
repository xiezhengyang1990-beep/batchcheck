# Batch Check: preview saved results or convert a recorded batch

This is the **v0.3 OpenAI Batch technical preview**, not a replacement for [stable v0.2](https://github.com/xiezhengyang1990-beep/batchcheck/releases/tag/v0.2).
Run the commands in this directory, whether you opened it from the repository or downloaded the preview ZIP.
No extra packages, network, OpenAI account or key are needed. The files supplied here are fictional; no real batch has been validated.
Tested on Linux with Python 3.12 and 3.13; Python 3.11 syntax was checked, but that runtime was not tested.

Want to sample the output without extracting a ZIP? Download the separate demo asset and run
`python3 -I -B BatchCheck-v0.3-demo.pyz`. It uses only its built-in fictional example.
It does not read your batch, write results, or resubmit jobs.

## 1. Ordinary export: preview what you have

```sh
python3 -B preview_unbound_files.py --folder examples/unbound
```

It looks for `output.jsonl` and `error.jsonl`. The counts are **lines in the files, not jobs**. Missing means the file was not found; a present zero-byte file has 0 rows. Exit 0 means a preview ran, not that either file had rows or that the batch is complete. This path always leaves the source unconfirmed and writes nothing.

For an optional text summary with both response counts and a supplied, unverified Batch snapshot:

```sh
python3 -B preview_unbound_files.py --folder examples/unbound --batch-metadata examples/unbound/batch_snapshot.json --response-signals --format text
```

Expect two local lines in each file, one observed HTTP error and one explicitly incomplete response. The saved snapshot says 6 total, 3 completed and 2 failed: the output numbers differ, the error numbers are the same. **Equal numbers do not prove the file came from this batch, that its records are valid, or that the batch is complete.** The preview does not read a snapshot unless you select it. The old JSON remains the default and the individual `--output` and `--error` options still work.

### Optional: inspect Chat Completions result shapes

For a separate fictional Chat Completions example:

    python3 -B preview_unbound_files.py --folder examples/chat --chat-signals --format text

Expect two generation-stop **lines** (one line contains two agreeing choices), one tool request,
one explicit refusal, one mixed row, and an HTTP error on the error-file side. For Responses use the
separate example above with --response-signals. The downloadable one-file demo remains a fixed
Responses example, not a reader for your files. For your Chat exports, use the folder or explicit
result-file flags; the saved body must have an explicit chat.completion envelope. A row enters at most one
bucket; multiple choices must agree to yield a specific choice signal. Unknown or contradictory
shapes are not resolved by guessing. A stop means generation stopped, not a successful job; tool
and legacy function requests do not show that anything was executed. A saved HTTP 4xx/5xx code is
a separate observation, never a model finish or proof of failure of the underlying work.
Other endpoint envelopes and Batch-only errors are counted only as outside Chat choices. Chat and Responses
can coexist, but they are different views of the same file lines and cannot be added. No request input, returned text, refusal text, IDs, or tool arguments are printed
or executed. Source stays unconfirmed; this does not authorize resubmission.

References: [OpenAI Batch guide](https://developers.openai.com/api/docs/guides/batch) and
[Chat Completions response specification](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create).

### Optional: preview a larger saved result file

Keep the default for ordinary files, especially exports with very long individual lines. If a result
file exceeds the ordinary 8,000,000-byte limit, opt in explicitly:

    python3 -B preview_unbound_files.py --large-file --folder examples/unbound --format text

Or replace the folder option with exactly one saved result file: `--output FILE.jsonl` or `--error FILE.jsonl`.
The mode reads one file at a time. Each file is limited to 16,000,000 bytes, 8,000 lines, 262,144 bytes
per line including its newline, and a cooperative 4-second scan budget. It refuses linked files.
If a file exceeds a limit, its counts are withheld and the command exits 2; a separate readable file
in the folder can still be shown. A saved Batch snapshot is read only if explicitly requested, as before.
Reaching the end, seeing useful lines, or matching the snapshot counts still does not verify source
or completeness, provide a receipt, or justify resubmitting. This option does not affect strict conversion.

## 2. Recorded batch: check local files before converting

```sh
python3 -B openai_batch_folder_to_csv.py --folder examples/checked --out-dir review-csv
```

Choose a new output directory. The fictional sample creates two CSVs and an observation JSON: one reported completion, one explicit expiry and one request without an observed result. Ordinary OpenAI exports do not include this project's download manifest. If you did not record the source at download, use the preview instead. [How to record the source at download](docs/record-source-at-download.md).

A passed local check means the saved Batch object, recorded file IDs and saved bytes agree. It does not prove origin, delivery or charges, and it is not a signed receipt. A missing line does not mean a job never ran. Neither path authorizes or performs retries.

For the one-command local build and synthetic smoke test, see [qa/README.md](qa/README.md).

## Compare saved request IDs (opt-in)

If totals match but the result files may contain missing, repeated, or unrelated rows, compare
them with the request JSONL you kept at submission.

Try the three bundled fictional files from the source folder before using your own data:

```sh
python3 -I -B ./preview_unbound_files.py --compare-request-ids --input ./examples/reconcile/requests.jsonl --output ./examples/reconcile/batch_output.jsonl --error ./examples/reconcile/batch_error.jsonl --format text
```

There are **5 request lines** and **5 result lines** (4 output + 1 error), but only **3 distinct
requests were seen**. The report shows **2 requests not seen in supplied results**, **1 extra
result ID**, and **1 ID repeated in the output file**. Checking just the totals misses all three.

OpenAI's
[Batch API guide](https://developers.openai.com/api/docs/guides/batch) says to match by
`custom_id`, not by line order. Run this from the source folder, using your original saved paths:

```sh
python3 -I -B ./preview_unbound_files.py --compare-request-ids \
  --input "./requests.jsonl" --output "./batch_output.jsonl" \
  --error "./batch_error.jsonl" --format text
```

Supply one request file and one or both result files. Omit a result option if you don't have that
file; the report then only describes the supplied results. An explicitly selected empty result
file is distinct from a file you didn't supply. Look for **request IDs not seen in supplied
results**, **result IDs not in the request file**, and **IDs repeated inside a file**. If both
result files are supplied, the report also counts distinct IDs seen in both. Counts are by
distinct ID, not lines or successful jobs; the tool never prints the actual IDs.

There are no partial match counts if a supplied file can't be read safely, has malformed or
unsuitable rows, or the request file is empty (exit 2). Use the ordinary file preview to examine
aggregate row shapes instead. This mode uses the usual 8,000,000-byte / 20,000-row per-file limits
and does not combine with folder, large-file, or Chat signal mode. No uploads, changes to the
original files, or retry commands. Even exact matches neither establish file origin nor prove
a batch is complete. The separate strict workflow still requires its own source evidence.
