# Synthetic first steps without a signing key

From a separate empty directory, point Python at the extracted source:

```sh
python3 -B /path/to/batchcheck/quickstart.py
python3 -B /path/to/batchcheck/quickstart.py --format jsonl
```

Both commands use the equivalent files under [quickstart](quickstart/): two requests, one successful attempt (**one delivered row**), and a missing attempt. The original data would be a valid success row with an empty technology list for **amber**; zero technologies does not mean zero delivered rows. Exact source URLs are fictional and retained in separate local mapping and original-list CSVs.

Expected:
```
Preflight: HOLD (MISSING_ATTEMPT)
Visible success for review: amber
Independent receipt gate: HOLD (RECEIPT_REQUIRED)
Manual retry-review list: []
```

The HOLD is intentional. The observed success is worth keeping, and the missing attempt still needs investigation. No receipt or trust root is supplied. Neither command signs, fetches, runs or automatically retries anything, or writes in the working directory.

To inspect the fields instead, start in the extracted project folder:

```sh
python3 -B preflight.py --format csv --batch fiction-batch-002 --source fiction-source \
  --manifest examples/quickstart/requests.csv --attempts examples/quickstart/attempts.csv \
  --request-map examples/quickstart/request-map.csv --requested-urls examples/quickstart/original-urls.csv --text
```

Use the JSONL files and `--format jsonl` for the other equivalent format. A nonzero HOLD exit is expected. To try the same check on your data, copy the CSV headers (or the JSONL envelope shape), keep the original URLs and IDs in a private map, and convert attempted rows from your own evidence. Do not infer a missing attempt, success count, or retry hint. The command does not ingest raw Apify exports directly.

There is a separate `python3 -B demo.py --format csv` demonstration of the verifier with its own **ephemeral DEMO** scope. That scope is rejected by the formal entry point. It cannot produce a formal retry-review list and isn't a receipt issuer.
