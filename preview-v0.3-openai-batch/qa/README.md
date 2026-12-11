# Batch Check: offline smoke test

From this v0.3 source-and-demo snapshot, run:

```sh
python3 -B qa/smoke.py
```

Expect ten PASS lines and exit 0 (exit 1 means a check failed). Tested with Linux Python 3.12
and 3.13. Python 3.11 syntax was checked but not tested in that runtime. Safe POSIX directory
reads are required; other platforms were not verified. No Git checkout, installs, account, root,
API, or network is required. Only the test's own temporary fixtures are created and removed.

The root of the staged tree must contain `preview_unbound_files.py`, `openai_batch_folder_to_csv.py`,
`BatchCheck-v0.3-demo.pyz`, and the three examples in `examples/unbound/`. The smoke test runs the
standalone artifact as a Python ZIP application, not its loose source or an extracted copy. If the
demo is missing, build or stage it before rerunning; the smoke test never downloads it.

The check exercises normal and partial exports, matching counts on unrelated fixtures, HTTP error
and incomplete responses, strict rejection without a manifest, default/explicit JSON compatibility,
and the ZIP demo versus the current CLI on identical synthetic inputs. Two checks generate a 12 MB
fixture inside the temporary folder only: default versus explicit mode, and a refused role with
no partial counts or misleading metadata comparison while the other role is still readable. The Chat check
compares six short fictional lines to their known counts, keeps HTTP separate, guards privacy, and
checks that the existing Responses projection stays identical. The committed JSON sample
captures the pre-change default output; review and update it deliberately only for an intended output
contract change. The demo check is sample-sized; it cannot prove that two builds agree on all inputs.
The child processes reject Python-level network, writes, and subprocess attempts. This is a development
guard for trusted candidate code, not a security sandbox. No real batch provenance or platform
behavior is tested.

## Rebuild this snapshot

From a clean copy of this preview source directory on Linux:

```sh
python3 -I -B qa/build_release.py
```

The builder validates the reviewed, exact source list and its SHA-256 values, creates a fresh demo
in a temporary staging area, and runs the smoke test against that staged tree. Only then does it
create and verify the deterministic ZIP, and put it at the new local output path. It does not
publish, overwrite an existing file, or use the previously built demo as an input. To build twice,
use different empty output paths with `--out /existing/local/folder/file.zip` and compare the printed
SHA-256 values. The local filesystem must support hard links for the final no-overwrite step.

The lock lists only this candidate's intended source members and the expected generated demo; it is
a reproducibility and review check, not an independent trust signature. To prepare an intentional
update, review the changed inputs, rebuild the demo with `python3 -I -B qa/build_demo.py /new/demo.pyz`,
and update the relevant source/demo hashes in `qa/release-lock.json` before running the release build.
If a folder is rejected, a write diagnosed by the QA guard is shown as a write attempt. Other failures
retain the original error message.

The ZIP is intended for a separate review before publication: MIT, these source files, documentation,
fixed synthetic samples, and offline QA. Do not add real input/output records, receipts, credentials,
local paths, or the private build and verification logs.

The local request-ID check covers reordered files, omissions, overlaps, repeated IDs, unrelated IDs, missing paths, and refusals without partial comparison counts.
