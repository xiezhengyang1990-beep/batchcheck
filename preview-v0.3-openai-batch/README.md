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

## 2. Recorded batch: check local files before converting

```sh
python3 -B openai_batch_folder_to_csv.py --folder examples/checked --out-dir review-csv
```

Choose a new output directory. The fictional sample creates two CSVs and an observation JSON: one reported completion, one explicit expiry and one request without an observed result. Ordinary OpenAI exports do not include this project's download manifest. If you did not record the source at download, use the preview instead. [How to record the source at download](docs/record-source-at-download.md).

A passed local check means the saved Batch object, recorded file IDs and saved bytes agree. It does not prove origin, delivery or charges, and it is not a signed receipt. A missing line does not mean a job never ran. Neither path authorizes or performs retries.

For the one-command local build and synthetic smoke test, see [qa/README.md](qa/README.md).
