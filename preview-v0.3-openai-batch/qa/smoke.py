"""One-command, synthetic-only maintenance check for the preview and standalone demo."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
PREVIEW = ROOT / "preview_unbound_files.py"
STRICT = ROOT / "openai_batch_folder_to_csv.py"
DEMO = ROOT / "BatchCheck-v0.3-demo.pyz"
EXAMPLES = ROOT / "examples/unbound"
CHAT_EXAMPLES = ROOT / "examples/chat"
GOLDEN = ROOT / "qa/fixtures/folder-preview.json"
NAMES = ("output.jsonl", "error.jsonl", "batch_snapshot.json")
FOOTER = b"Source unconfirmed. No files written. Do not resubmit based on this preview.\n"

# A guard for our trusted source in smoke tests, not a sandbox for unknown executables.
# The only suite case involving an output directory must not attempt to create it.
RUN_READ_ONLY = r"""
import os, runpy, sys

def deny_write_and_network(event, args):
    if event.startswith(("socket.", "urllib.", "http.", "subprocess.")) or event in {
        "os.system", "os.exec", "os.posix_spawn", "os.fork",
    }:
        raise RuntimeError("smoke test blocked a network or subprocess attempt")
    if event in {"os.mkdir", "os.rename", "os.remove", "os.rmdir", "os.link", "os.symlink",
                 "os.chmod", "os.chown", "os.truncate", "os.utime", "os.setxattr", "os.removexattr"} or (
        event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
    ):
        # Emit the typed event before raising, so a caught exception cannot hide a denied write.
        os.write(2, ("BATCHCHECK_SMOKE_BLOCKED_WRITE " + event + "\n").encode("ascii"))
        raise RuntimeError("smoke test blocked a filesystem write")

sys.argv = sys.argv[1:]
sys.addaudithook(deny_write_and_network)
runpy.run_path(sys.argv[0], run_name="__main__")
"""

class Failure(Exception):
    pass


def check(ok, why):
    if not ok:
        raise Failure(why)


def call(program, *args, cwd, expect=0):
    p = subprocess.run([sys.executable, "-I", "-B", "-c", RUN_READ_ONLY, str(program), *map(str,args)],
                       cwd=cwd, capture_output=True, timeout=8, check=False)
    diagnostics = p.stderr.decode("utf-8", errors="replace").splitlines()
    prefix = "BATCHCHECK_SMOKE_BLOCKED_WRITE "
    write_event = next((line.removeprefix(prefix) for line in diagnostics if line.startswith(prefix)), None)
    if write_event is not None:
        who = "strict importer" if program == STRICT else program.name
        raise Failure(f"{who} attempted a write ({write_event}); blocked by the smoke test")
    if p.returncode != expect:
        # Keep the actual exception/message (the tail of Python stderr), not a guessed explanation.
        detail = next((line.strip() for line in reversed(diagnostics) if line.strip()), "")
        suffix = f"; {detail}" if detail else ""
        raise Failure(f"{program.name}: expected exit {expect}, got {p.returncode}{suffix}")
    return p.stdout, p.stderr


def preview_json(*args, cwd, expect=0):
    stdout, stderr = call(PREVIEW, *args, cwd=cwd, expect=expect)
    check(not stderr, "preview wrote unexpected stderr")
    try:
        report = json.loads(stdout)
    except ValueError:
        raise Failure("preview did not emit valid JSON") from None
    check(report["source_status"] == "UNCONFIRMED" and report["joined_to_target_batch"] is False
          and report["files_written"] == 0 and report["retry_advice"] is False, "preview crossed a read-only boundary")
    return stdout, report


def create_case(root, label, files):
    folder = root / label
    folder.mkdir()
    for filename, data in files.items():
        (folder / filename).write_bytes(data)
    return folder


def tree(root):
    def file_sha(item):
        with item.open("rb") as file:
            return hashlib.file_digest(file, "sha256").digest()
    return {item.relative_to(root): file_sha(item) if item.is_file() else None for item in root.rglob("*")}


def generate_large_output(path):
    """Use exactly 12,000,000 bytes in 5,000 ordinary synthetic JSONL rows."""
    with path.open("xb") as file:
        for i in range(5_000):
            prefix = (f'{{"custom_id":"fictional-large-{i}","error":null,"response":{{"status_code":200,'
                      f'"body":{{"status":"completed","output":"').encode()
            tail = b'"}}}\n'
            record = prefix + b"x" * (2400 - len(prefix) - len(tail)) + tail
            check(len(record) == 2400, "synthetic fixture row size drifted")
            file.write(record)


def flags(folder):
    return ("--folder", folder, "--batch-metadata", folder/"batch_snapshot.json",
            "--response-signals", "--format", "text")


def run():
    check(not sys.argv[1:], "run qa/smoke.py without arguments; it uses bundled synthetic fixtures")
    check(sys.version_info >= (3,11), "Python 3.11+ is required")
    check(all(hasattr(os,n) for n in ("O_DIRECTORY","O_NOFOLLOW","O_NONBLOCK")),
          "this smoke test needs a POSIX platform with safe folder reads (for example, Linux/macOS)")
    for path in (PREVIEW, STRICT, DEMO, GOLDEN, *(EXAMPLES / n for n in NAMES)):
        check(path.is_file(), f"missing {path.relative_to(ROOT)}; run from a staged v0.3 tree (see qa/README.md)")
    samples = {n:(EXAMPLES/n).read_bytes() for n in NAMES}
    for n in ("output.jsonl", "error.jsonl"):
        check((CHAT_EXAMPLES/n).is_file(), f"missing synthetic Chat fixture {n}")
    with tempfile.TemporaryDirectory(prefix="batchcheck-smoke-") as temporary:
        area = Path(temporary).resolve()
        cwd = create_case(area, "empty-working-dir", {})
        both = create_case(area, "normal-folder", samples)
        one = create_case(area, "output-only", {"output.jsonl": samples["output.jsonl"]})
        none = create_case(area, "missing-both", {})
        strict_input = create_case(area, "no-independent-manifest", {"batch.json": samples["batch_snapshot.json"]})
        want_csv = area/"must-not-exist"
        record = json.loads(samples["batch_snapshot.json"])
        record["request_counts"] = {"total":4,"completed":2,"failed":2}
        match_record = (json.dumps(record,sort_keys=True)+"\n").encode()
        match = create_case(area, "same-counts-original", {**samples,"batch_snapshot.json":match_record})
        # Keep counts and response shapes, but substitute unrelated synthetic IDs in the result files.
        unrelated = {n:samples[n].replace(b"fictional-",b"unrelated-") for n in ("output.jsonl","error.jsonl")}
        check(all(unrelated[n]!=samples[n] for n in unrelated), "unrelated control did not change both files")
        wrong = create_case(area, "same-counts-unrelated", {**unrelated,"batch_snapshot.json":match_record})
        download = create_case(area, "single-file-download", {DEMO.name: DEMO.read_bytes()})
        before = tree(area)

        default, normal = preview_json("--folder", both, cwd=cwd)
        check([f["rows_seen"] for f in normal["files"]] == [2,2], "ordinary result folder did not describe both roles")
        print("PASS 1/9: ordinary result folder")
        _, single = preview_json("--folder", one, cwd=cwd)
        check([f["status"] for f in single["files"]] == ["SCANNED","MISSING"], "one missing result file was misreported")
        _, missing = preview_json("--folder", none, cwd=cwd, expect=2)
        check([f["status"] for f in missing["files"]] == ["MISSING","MISSING"], "empty folder did not report both absent")
        missing_text, no_stderr = call(PREVIEW, "--folder", none, "--format", "text", cwd=cwd, expect=2)
        check(not no_stderr and missing_text.splitlines()[0].startswith(b"No result files were found here."),
              "missing-files next step not shown")
        print("PASS 2/9: one or both files missing, with correct exit codes")

        _, valid_match = preview_json("--folder", match, "--batch-metadata", match/"batch_snapshot.json", cwd=cwd)
        _, wrong_match = preview_json("--folder", wrong, "--batch-metadata", wrong/"batch_snapshot.json", cwd=cwd)
        check(valid_match == wrong_match, "same synthetic shapes and counts should produce the same aggregate report")
        compare = wrong_match["batch_metadata_comparison"]
        check(all(f["count_comparison"]=="RAW_ROW_COUNT_MATCH" for f in compare["roles"])
              and compare["metadata_authenticated"] is False and compare["batch_source_confirmed"] is False,
              "matching numbers were treated as evidence of source")
        text, notes = call(PREVIEW, *flags(wrong), cwd=cwd)
        check(not notes and b"matching counts prove neither" in text and text.endswith(FOOTER),
              "same numbers must not silently imply same batch")
        print("PASS 3/9: matching counts on unrelated data do not establish source")

        explicit, signal = preview_json("--folder", both, "--response-signals", cwd=cwd)
        out, err=[f["response_signals"]["exclusive_row_counts"] for f in signal["files"]]
        check((out["completed_envelope_rows"],out["observed_incomplete_rows"],err["observed_http_failure_rows"],
               err["completed_envelope_rows"])==(1,1,1,0), "HTTP error or incomplete row was misclassified")
        check(all(sum(bucket.values())==2 for bucket in (out,err)), "exclusive signals did not partition input rows")
        check([f["shape_counts"]["completed_shape_rows"] for f in signal["files"]]==[1,0],
              "failed/incomplete shapes counted as success")
        check(b"response_signals" in explicit, "opt-in signals missing")
        strict_out, strict_err = call(STRICT, "--folder", strict_input, "--out-dir", want_csv, cwd=cwd, expect=2)
        check(not strict_out and b"download-manifest.json" in strict_err and not want_csv.exists(),
              "strict missing-manifest case did not reject without output")
        print("PASS 4/9: HTTP and incomplete are not successes; strict missing manifest writes nothing")

        explicit_json, _ = preview_json("--folder", both, "--format", "json", cwd=cwd)
        # Normalize only OS newline convention. Any JSON key/value/order/space drift should be reviewed.
        pinned = GOLDEN.read_bytes().replace(b"\r\n",b"\n")
        check(default.replace(b"\r\n",b"\n")==explicit_json.replace(b"\r\n",b"\n")==pinned,
              "default or explicit JSON changed against the frozen compatibility fixture")
        print("PASS 5/9: legacy and explicit JSON match the public-safe compatibility sample")

        new_demo = download/DEMO.name
        with zipfile.ZipFile(new_demo) as archive:
            check(all(archive.read("demo_fixtures/"+n)==b for n,b in samples.items()),
                  "demo contains stale or different synthetic fixtures")
        demo_out, demo_err = call(new_demo, cwd=download)
        ref, ref_err = call(PREVIEW, *flags(both), cwd=cwd)
        heading, delimiter, body = demo_out.partition(b"\n\n")
        check(not demo_err and not ref_err and delimiter and b"bundled synthetic files only" in heading
              and b"No local data was scanned" in heading and body==ref and body.endswith(FOOTER),
              "demo report did not match the current CLI for its shipped examples")
        ignored_out, ignored_err = call(new_demo, "--folder", wrong, cwd=download, expect=2)
        check(not ignored_out and b"accepts no arguments" in ignored_err and str(wrong).encode() not in ignored_err,
              "demo must reject caller paths without exposing them")
        check(tree(area)==before, "an entry point changed a synthetic input or created a runtime file")
        print("PASS 6/9: single-file demo matched CLI and rejected external input")

        # Generate the larger fixture in our temporary folder, never in the source or shipped demo.
        saved = json.loads(samples["batch_snapshot.json"])
        saved["request_counts"] = {"total": 5002, "completed": 5000, "failed": 2}
        mixed = create_case(area, "large-output-and-rejected-error", {
            "batch_snapshot.json": (json.dumps(saved, sort_keys=True) + "\n").encode(),
            # A valid error line is seen before the next line exceeds the cap.
            "error.jsonl": samples["error.jsonl"].splitlines(keepends=True)[0] + b"x" * 262_144 + b"\n",
        })
        generate_large_output(mixed/"output.jsonl")
        large_before = tree(area)

        _, old_large = preview_json("--output", mixed/"output.jsonl", cwd=cwd, expect=2)
        old_file = old_large["files"][0]
        check(old_file["reason"] == "FILE_LIMIT" and "rows_seen" not in old_file and
              "large_file_preview" not in old_large, "ordinary preview no longer enforces its default file size limit")
        _, opt_in = preview_json("--large-file", "--output", mixed/"output.jsonl", cwd=cwd)
        observed = opt_in["files"][0]
        check(observed["rows_seen"] == 5000 and observed["large_file_scan"]["read_bytes"] == 12_000_000 and
              opt_in["large_file_preview"]["batch_completeness"] == "NOT_ASSESSED",
              "explicit large-file mode did not scan 12MB without claiming batch completeness")
        print("PASS 7/9: default refuses 12MB; explicit large-file preview scans 5,000 lines")

        mixed_args = ("--large-file", "--folder", mixed, "--batch-metadata", mixed/"batch_snapshot.json")
        _, view = preview_json(*mixed_args, cwd=cwd, expect=2)
        good, bad = view["files"]
        good_cmp, bad_cmp = view["batch_metadata_comparison"]["roles"]
        check(good["role"] == "output" and good["rows_seen"] == 5000 and
              good_cmp["count_comparison"] == "RAW_ROW_COUNT_MATCH", "other result role lost its valid local observation")
        check(bad["role"] == "error" and bad["status"] == "UNAVAILABLE" and
              bad["reason"] == "LARGE_LINE_BYTE_LIMIT" and
              bad["large_file_scan"]["status"] == "NO_FULL_FILE_PREVIEW" and
              not ({"rows_seen","shape_counts","within_this_file_only","response_signals"} & bad.keys()),
              "limited role leaked partial counts or did not report the withheld preview")
        check(bad_cmp["reported_request_count"] == 2 and bad_cmp["local_rows_seen"] is None and
              bad_cmp["count_comparison"] == "NOT_COMPARABLE" and
              bad_cmp["not_comparable_reason"] == "LOCAL_ROW_COUNT_UNAVAILABLE",
              "saved platform counts were used as local evidence for a refused file")
        rendered, stderr = call(PREVIEW, *mixed_args, "--format", "text", cwd=cwd, expect=2)
        check(not stderr and b"No partial counts are shown." in rendered and
              b"Output (output.jsonl): read 5,000 raw rows." in rendered and
              b"Error: reported 2 failed; local row count unavailable." in rendered and rendered.endswith(FOOTER),
              "text did not explain usable role and withheld incomplete role separately")
        check(tree(area) == large_before, "large-file preview changed an input or wrote an output file")
        print("PASS 8/9: limited role withholds all local counts; other role and metadata stay separate")

        # Both sets of counts may describe a line; never sum the two views. Only the Chat keys are additive.
        chat_args = ("--folder", CHAT_EXAMPLES, "--response-signals")
        _, previous = preview_json(*chat_args, cwd=cwd)
        chat_stdout, chat = preview_json("--chat-signals", *chat_args, cwd=cwd)
        without = dict(chat)
        del without["chat_signals_note"]
        without["files"] = [{k:v for k,v in f.items() if k != "chat_signals"} for f in chat["files"]]
        check(without == previous, "Chat preview changed the existing envelope counts")
        output, errors = chat["files"]
        got = output["chat_signals"]["exclusive_row_counts"]
        transport = errors["chat_signals"]["exclusive_row_counts"]
        positives = {k:n for k,n in got.items() if n}
        check(output["rows_seen"] == 5 and positives == {
            "generation_stop_rows":2, "tool_request_rows":1, "explicit_refusal_rows":1,
            "mixed_or_conflicting_rows":1,
        }, "Chat multi-choice, stop, tool, refusal, or mixed classification regressed")
        check(errors["rows_seen"] == 1 and {k:n for k,n in transport.items() if n} == {"http_error_status_rows":1},
              "saved HTTP error was misread as a model choice or business outcome")
        chat_text, stderr = call(PREVIEW, "--chat-signals", *chat_args, "--format", "text", cwd=cwd)
        check(not stderr and b"Chat result lines: generation stopped 2" in chat_text and
              b"not a completed job" in chat_text and b"does not show that a tool or function ran" in chat_text and
              b"do not add them." in chat_text and chat_text.endswith(FOOTER),
              "Chat text stopped guarding against business success, tool execution, or added views")
        check(b"FICTION_" not in chat_text + chat_stdout and os.fsencode(ROOT) not in chat_text + chat_stdout,
              "Chat preview exposed synthetic request, refusal, tool details, or a path")
        check(tree(area) == large_before, "Chat preview created a runtime output")
        print("PASS 9/9: Chat counts one result line, keeps HTTP separate, and does not expose or execute payloads")
    print("9/9 checks passed; no network, account, installs, or test leftovers.")


if __name__ == "__main__":
    try:
        run()
    except (Failure, OSError, ValueError, KeyError, IndexError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        raise SystemExit(1)
