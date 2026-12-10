# A batch is missing a result. What can you keep?

You have one successful row in your export and one request with no matching attempt. Batch Check v0.2 shows what you can preserve for review, without putting missing work on a retry list.

## Run the example

In an empty directory with Git and Python 3.11+ (no Python packages needed):

```sh
git clone --depth 1 --branch v0.2 https://github.com/xiezhengyang1990-beep/batchcheck.git
cd batchcheck
python3 -B quickstart.py
python3 -B quickstart.py --format jsonl
```

- **amber:** one reported successful row to keep for review. Its technology list can be empty; that still counts as one row.
- **moss:** no matching attempt was exported. Check the source before assuming it never ran.
- **Batch:** no independent receipt. The gate says `HOLD (RECEIPT_REQUIRED)`; the manual retry-review list is `[]`.

## Point it at your own CSVs

Start with copies of the example files in the same checkout:

```sh
mkdir -p local-input
cp examples/quickstart/requests.csv local-input/requests.csv
cp examples/quickstart/attempts.csv local-input/attempts.csv
python3 -B preflight.py --format csv --batch fiction-batch-002 --source fiction-source --manifest local-input/requests.csv --attempts local-input/attempts.csv --text
python3 -B batchcheck.py --format csv --batch fiction-batch-002 --source fiction-source --seal fiction-seal --manifest local-input/requests.csv --attempts local-input/attempts.csv
```

With these files, preflight exits **2** for the missing attempt. For inputs that pass its local checks, it can exit **0**; that doesn't verify a receipt. The second command prints JSON and exits **2** because there is no receipt. The sample seal is just an ID.

Next, replace the two CSVs with your normalized data and update `--batch` and `--source`. Start with preflight. See the [CSV format](https://github.com/xiezhengyang1990-beep/batchcheck/blob/v0.2/README.md#input-formats-and-receipt).

- Use the same `item_id` and stable `input_ref` (such as `ref-a`) in both CSVs. For URL jobs, tie this ID to the original request URL, not the redirect. Do not put a full URL into `input_ref`.
- Keep the true attempt order for each item: `sequence` starts at 1. If you only have attempt 2, keep it as 2 and look for attempt 1. Preflight stays HOLD (ATTEMPT_SEQUENCE_GAP). Do not invent a row or renumber the export.
- A missing attempt row means the export did not show one. It does not mean the job never ran.
- If you downloaded the CSV starter ZIP, follow its included README. It uses `blank/` and `example/` paths; the commands above use `local-input/` in the repository checkout.

Batch Check runs offline. It doesn't ingest raw Apify exports, prove your original log was complete, or run any retries. Without an independent receipt, do not use the report as a reason to resubmit any job.
