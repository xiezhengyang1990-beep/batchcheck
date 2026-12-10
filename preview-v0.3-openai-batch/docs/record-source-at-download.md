# Save a Batch Check source record when you download

Already have a download script for OpenAI Batch? Keep using it. Add one small record alongside the files **as your script saves them**, so a later local check can catch accidental mix-ups. This example is for saved `/v1/responses` Batch files.

## Add two files to each batch folder

1. **`batch.json`:** save the Batch object from [Retrieve batch](https://developers.openai.com/api/reference/resources/batches/methods/retrieve). The checker needs `object: "batch"`, `id`, `input_file_id`, `output_file_id`, and `error_file_id`.
2. **`download-manifest.json`:** when your script successfully saves each [file's content](https://developers.openai.com/api/reference/resources/files/methods/content), record the role and the **file ID it requested**, relative filename, and SHA-256 of the **exact saved bytes**. Compute lowercase hex, 64 characters (Python: `hashlib.sha256(saved_bytes).hexdigest()`). Don't hash decoded text or rewrite line endings. Write the manifest only after all referenced files are safely saved.

The roles `input`, `output`, and `error` match the Batch object's `*_file_id` fields. Use one entry per non-null ID. Input is required; for a genuinely absent output or error ID use explicit `null` in `batch.json` and omit its manifest entry. Don't turn a failed download into `null`. Use distinct plain files inside that batch folder, with relative names like `raw/outputs.jsonl`; no absolute paths, `..`, or links.

## Fictional manifest for the walkthrough

These hashes match the included fictional files only. All three IDs below match the example `batch.json`.

```json
{
  "schema": 1,
  "batch_id": "batch_fiction_EXAMPLE",
  "files": [
    {"role": "input", "file_id": "file-fiction-input", "relative_file": "raw/requests.jsonl",
     "sha256": "d3ec9d6498b90a91d839a94c8defdf8a79405b549b643967d677dd77115521e7"},
    {"role": "output", "file_id": "file-fiction-output", "relative_file": "raw/outputs.jsonl",
     "sha256": "a77cabcab13d18b84ebe1cf0040551f9db1b592e01e28e41de090dabe7be357b"},
    {"role": "error", "file_id": "file-fiction-error", "relative_file": "raw/errors.jsonl",
     "sha256": "aa66b8044078411aaa353000c1900373c92cfbd348b8d2914b653e542da94682"}
  ]
}
```

From the unzipped walkthrough, use a new output folder:

```sh
python3 -B openai_batch_folder_to_csv.py --folder examples/checked --out-dir review-csv
```

OpenAI documents the Batch object and file content. We haven't verified any official UI or API that supplies this Batch Check-specific manifest. **If you only have loose files now, use the read-only preview. Don't create or refresh a manifest after the fact.** Matching local records are not an independent signed receipt, proof of delivery or charges, or permission to resubmit. Nothing is retried by this tool.
