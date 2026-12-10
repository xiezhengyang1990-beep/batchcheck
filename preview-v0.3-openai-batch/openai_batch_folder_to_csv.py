"""Private offline conversion of one locally checked OpenAI /v1/responses Batch folder."""
import argparse
import collections
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import sys

SOURCE = "openai-batch-export-local"
MAX_INPUT = 8_000_000  # Narrow feasibility limits, not API limits.
MAX_CSV = 2_000_000    # v0.2 bound
MAX_ROWS = 20_000
BATCH_ID = re.compile(r"batch_[A-Za-z0-9][A-Za-z0-9_-]{0,119}\Z")
FILE_ID = re.compile(r"file[-_][A-Za-z0-9][A-Za-z0-9_-]{0,119}\Z")
COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_METADATA = 64_000
ROLES = ("input", "output", "error")
METADATA_NAMES = {"batch.json", "download-manifest.json"}
HEAD = ("batch_id", "source_id", "item_id", "input_ref")
ATTEMPT = HEAD + ("attempt_id", "sequence", "state", "output_count", "retry_hint", "error_code")


class Bad(Exception):
    pass


class FileSizeLimit(Bad):
    def __init__(self, count, limit, at_least=False):
        self.count = count
        self.limit = limit
        self.at_least = at_least


def raw_limit_message(role, error):
    amount = f"{'at least ' if error.at_least else ''}{error.count:,}"
    return (
        f"RAW_JSONL_SIZE_LIMIT: {role} JSONL is {amount} bytes; limit is {error.limit:,} bytes. "
        "No CSV written. The bundled read-only preview cannot scan this oversized file either. "
        "You can preview other original files within the preview's size limit; "
        "do not treat arbitrary slices as a complete batch."
    )


def unique_keys(pairs):
    d = {}
    for key, value in pairs:
        if key in d:
            raise ValueError("duplicate JSON key")
        d[key] = value
    return d


def illegal_constant(_):
    raise ValueError("non-JSON constant")


def finite_float(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("out-of-range JSON number")
    return value


def relative_parts(value):
    if not isinstance(value, str):
        raise Bad("unsafe relative filename")
    parts = value.split("/")
    if (not 1 <= len(parts) <= 8 or any(not COMPONENT.fullmatch(p) for p in parts)
            or any(p in {".", ".."} for p in parts)):
        raise Bad("unsafe relative filename")
    return parts


def read_local(root_fd, name, limit):
    parts = relative_parts(name)
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        item_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            st = os.fstat(item_fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise Bad("not a plain single-link file inside the selected folder")
            if st.st_size > limit:
                raise FileSizeLimit(st.st_size, limit)
            with os.fdopen(item_fd, "rb", closefd=False) as stream:
                blob = stream.read(limit + 1)
        finally:
            os.close(item_fd)
        if len(blob) > limit:
            # Only the bounded read is known if the file grew after fstat.
            raise FileSizeLimit(len(blob), limit, at_least=True)
        return blob
    finally:
        os.close(fd)


def metadata(root_fd, name):
    try:
        blob = read_local(root_fd, name, MAX_METADATA)
        value = json.loads(blob.decode("utf-8"), object_pairs_hook=unique_keys,
                           parse_constant=illegal_constant, parse_float=finite_float)
    except (OSError, ValueError, UnicodeError, RecursionError, Bad):
        raise Bad(f"missing, unsafe or malformed {name}") from None
    if not isinstance(value, dict):
        raise Bad(f"malformed {name}")
    return value


def checked_snapshot(folder):
    if any(not hasattr(os, attr) for attr in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK")):
        raise Bad("platform does not support safe folder-only reads")
    try:
        root_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise Bad("cannot open the selected folder safely") from None
    try:
        batch = metadata(root_fd, "batch.json")
        local = metadata(root_fd, "download-manifest.json")
        batch_id = batch.get("id")
        if (batch.get("object") != "batch" or not isinstance(batch_id, str)
                or not BATCH_ID.fullmatch(batch_id)):
            raise Bad("invalid saved Batch object or batch id")
        if set(local) != {"schema", "batch_id", "files"} or type(local["schema"]) is not int or local["schema"] != 1:
            raise Bad("unsupported download-manifest shape")
        if local["batch_id"] != batch_id:
            raise Bad("Batch id does not match the saved download manifest")
        expected = {}
        for role in ROLES:
            name = role + "_file_id"
            if name not in batch:
                raise Bad(f"Batch object missing explicit {role} file id")
            key = batch[name]
            if key is None and role != "input":
                continue
            if not isinstance(key, str) or not FILE_ID.fullmatch(key):
                raise Bad(f"invalid {role} file id")
            if key in expected.values():
                raise Bad("Batch object repeats one file id across roles")
            expected[role] = key
        entries = local["files"]
        if not isinstance(entries, list) or len(entries) > len(ROLES):
            raise Bad("invalid role list in download manifest")
        found, seen_names = {}, set()
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"role", "file_id", "relative_file", "sha256"}:
                raise Bad("invalid file record in download manifest")
            role = entry["role"]
            if not isinstance(role, str) or role not in expected or role in found:
                raise Bad("unexpected or duplicate role in download manifest")
            if entry["file_id"] != expected[role]:
                raise Bad(f"{role}: file id does not match saved Batch object")
            name = entry["relative_file"]
            relative_parts(name)
            if name in METADATA_NAMES or name in seen_names:
                raise Bad("manifest reuses a reserved name or one file across roles")
            if not isinstance(entry["sha256"], str) or not HEX.fullmatch(entry["sha256"]):
                raise Bad(f"{role}: missing or invalid recorded SHA-256")
            try:
                blob = read_local(root_fd, name, MAX_INPUT)
            except FileSizeLimit as e:
                raise Bad(raw_limit_message(role, e)) from None
            except (OSError, Bad):
                raise Bad(f"{role}: missing, unsafe or unreadable file within folder") from None
            if hashlib.sha256(blob).hexdigest() != entry["sha256"]:
                raise Bad(f"{role}: saved SHA-256 does not match current file bytes")
            seen_names.add(name)
            found[role] = blob
        if found.keys() != expected.keys():
            raise Bad("download manifest is missing a required role")
        # Raw data remains only in this captured local snapshot. The converter never opens files again.
        return batch_id, found
    finally:
        os.close(root_fd)


def read(blob, lane):
    if blob is None:
        return []
    try:
        lines = blob.decode("utf-8").split("\n")
    except UnicodeDecodeError:
        raise Bad(f"{lane}: could not read as UTF-8 JSONL") from None
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > MAX_ROWS:
        raise Bad(f"{lane}: too many rows for prototype")
    rows = []
    for line_no, line in enumerate(lines, 1):
        try:
            row = json.loads(line, object_pairs_hook=unique_keys, parse_constant=illegal_constant, parse_float=finite_float)
            custom = row.get("custom_id") if isinstance(row, dict) else None
            if not isinstance(custom, str) or not custom.strip() or len(custom.encode("utf-8")) > 512:
                raise ValueError("no usable identity")
        except (ValueError, UnicodeError, RecursionError):
            raise Bad(f"{lane} row {line_no}: malformed JSONL or unusable custom_id") from None
        rows.append((line_no, custom, row))
    return rows


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def outcome(lane, row):
    response, error = row.get("response"), row.get("error")
    if not {"response", "error"} <= row.keys():
        return "unknown", "", "UNRECOGNIZED_ENVELOPE"
    if lane == "output" and isinstance(response, dict) and error is None:
        body = response.get("body")
        if type(response.get("status_code")) is int and response["status_code"] == 200 and isinstance(body, dict) and body.get("status") == "completed":
            # Count the observed completed response envelope only, not messages, delivered effects, or usage.
            return "succeeded", "1", ""
    if lane == "error" and response is None and isinstance(error, dict) and error.get("code") == "batch_expired":
        # Zero observed response envelopes in this explicit expiration row; not proof of no billing/effects.
        return "failed", "0", "batch_expired"
    return "unknown", "", "UNCLASSIFIED_EVIDENCE"


def csv_text(filename, cols, rows):
    if len(rows) > MAX_ROWS:
        raise Bad("normalized data exceeds Batch Check v0.2 row limit")
    stream = io.StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows([cols, *rows])
    text = stream.getvalue()
    size = len(text.encode("utf-8"))
    if size > MAX_CSV:
        raise Bad(
            f"NORMALIZED_CSV_SIZE_LIMIT: {filename} would be {size:,} bytes; "
            f"Batch Check v0.2 limit is {MAX_CSV:,} bytes. No CSV written. "
            "You can preview the original JSONL files that are within the read-only preview's size limit; "
            "do not treat arbitrary slices as a complete batch."
        )
    return text


def convert(out_dir, snapshot):
    original_batch_id, blobs = snapshot
    batch_id = "batch-" + digest("batchcheck-openai-label-v2\0" + original_batch_id)
    manifest = read(blobs["input"], "input")
    if not manifest:
        raise Bad("input: original request list must not be empty")
    position, ledger = collections.defaultdict(list), collections.defaultdict(list)
    only_aliases = {}
    def keys(custom):
        key = digest("batchcheck-openai-local-v1\0" + original_batch_id + "\0" + custom)
        alias = "job-" + key
        if alias in only_aliases and only_aliases[alias] != custom:
            raise Bad("local alias collision; no outputs written")
        only_aliases[alias] = custom
        return alias, "ref-" + key, "slot-" + key
    requests, attempts = [], []
    for n, custom, row in manifest:
        if row.get("method") != "POST" or row.get("url") != "/v1/responses" or not isinstance(row.get("body"), dict):
            raise Bad(f"input row {n}: only saved POST /v1/responses request rows are supported")
        alias, ref, _ = keys(custom)
        position[alias].append(n)
        requests.append((batch_id, SOURCE, alias, ref))
    for lane in ("output", "error"):
        for n, custom, row in read(blobs.get(lane), lane):
            alias, ref, slot = keys(custom)
            # Compare full canonical snapshots in memory. Never emit the row or its payload digest.
            sig = digest(lane + "\0" + json.dumps(row, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False))
            ledger[alias].append((sig, lane, n, outcome(lane, row), ref, slot))
    audit_rows = []
    for alias in sorted(position.keys() | ledger.keys()):
        group = ledger[alias]
        variants = sorted({e[0] for e in group})
        conflict = len(variants) > 1
        # Output order is deterministically independent of native line ordering.
        for sig, lane, n, (state, count, error), ref, slot in sorted(group):
            if conflict:
                state, count = "unknown", ""
                error = "IMPORT_CONFLICT_A" if sig == variants[0] else "IMPORT_CONFLICT_B"
            # One source result slot per custom_id within one batch, never the provider's attempt order.
            attempts.append((batch_id, SOURCE, alias, ref, slot, "1", state, count, "", error))
        kinds = (["DUPLICATE_REQUEST_ID"] if len(position[alias]) > 1 else [])
        if not group:
            kinds.append("NO_ROW_OBSERVED")
        elif not position[alias]:
            kinds.append("ORPHAN_RESULT")
        if conflict:
            kinds.append("CONFLICTING_RESULT_ROWS")
        if len(group) > len(variants):
            kinds.append("REPEATED_IDENTICAL_ROW")
        if any(e[3][0] == "unknown" for e in group):
            kinds.append("UNCLASSIFIED_EVIDENCE")
        audit_rows.append({"item_id": alias, "original_input_lines": position[alias],
            "evidence_rows": [{"role": lane, "line": n, "reported_kind": state}
                              for _, lane, n, (state, _, _), _, _ in sorted(group)],
            "flags": kinds})
    report = {
        "mode": "OBSERVATION_ONLY", "receipt_verified": False, "execution_authorized": False,
        "retry_review_items": [], "performed_actions": 0,
         "source_binding": "LOCAL_METADATA_AND_BYTES_AGREE_ONLY",
        "independent_source_authority_verified": False,
        "batch_id": batch_id, "source_id": SOURCE,
        "files_supplied": {role: role in blobs for role in ROLES},
        "counting_rule": "Observed response envelopes, not verified delivery or charges.",
        "sequence_rule": "One normalized result slot per custom_id, not provider attempt history.",
        "items": audit_rows,
    }
    texts = {"requests.csv": csv_text("requests.csv", HEAD, requests),
             "attempts.csv": csv_text("attempts.csv", ATTEMPT, attempts),
             "import-observations.json": json.dumps(report, sort_keys=True, indent=2) + "\n"}
    # Parse and validate all source data first. Never overwrite existing exports.
    try:
        out_dir.mkdir(mode=0o700)
        for name, text in texts.items():
            with (out_dir / name).open("x", encoding="utf-8", newline="") as stream:
                stream.write(text)
    except FileExistsError:
        raise Bad("destination already exists; did not replace any file") from None
    except OSError:
        raise Bad("could not write the new directory; remove any partial draft before reuse") from None
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--folder", type=Path, required=True, help="one saved batch export folder")
    p.add_argument("--out-dir", type=Path, required=True, help="new directory, not the source folder")
    a = p.parse_args()
    try:
        report = convert(a.out_dir, checked_snapshot(a.folder))
    except Bad as e:
        print(f"UNSIGNED IMPORT STOPPED: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"mode": report["mode"], "receipt_verified": False, "source_binding": report["source_binding"],
                      "batch_id": report["batch_id"], "source_id": report["source_id"],
                      "items": len(report["items"]), "performed_actions": 0, "retry_review_items": []}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
