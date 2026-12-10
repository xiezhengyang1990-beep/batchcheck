"""Private aggregate-only local OpenAI Batch JSONL file preview. No assignments or writes."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import sys

ROLES = ("input", "output", "error")
CLI_RESULT_NAMES = (("output", "output.jsonl"), ("error", "error.jsonl"))
MAX_BYTES = 8_000_000
MAX_ROWS = 20_000
MAX_FILES = 12
MAX_METADATA_BYTES = 64_000
COUNT_FIELDS = ("total", "completed", "failed")
TERMINAL_REPORTED_STATES = frozenset({"completed", "failed", "expired", "cancelled"})
IN_PROGRESS_REPORTED_STATES = frozenset({"validating", "in_progress", "finalizing", "cancelling"})


class Unreadable(Exception):
    pass


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def nonfinite(_):
    raise ValueError("nonfinite")


def finite(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("nonfinite")
    return value


def read_selected(path, dir_fd=None):
    if any(not hasattr(os, attr) for attr in ("O_NOFOLLOW", "O_NONBLOCK")):
        raise Unreadable("SAFE_FILE_READ_UNAVAILABLE")
    try:
        f = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        try:
            info = os.fstat(f)
            if not stat.S_ISREG(info.st_mode):
                raise Unreadable("NOT_A_REGULAR_FILE")
            if dir_fd is not None and info.st_nlink != 1:
                raise Unreadable("LINKED_FILE_REFUSED")
            with os.fdopen(f, "rb", closefd=False) as stream:
                data = stream.read(MAX_BYTES + 1)
        finally:
            os.close(f)
    except FileNotFoundError:
        # Folder mode has fixed basenames so a missing result is not an unreadable path.
        raise Unreadable("MISSING_FILE" if dir_fd is not None else "FILE_UNREADABLE_OR_LINK") from None
    except OSError:
        raise Unreadable("FILE_UNREADABLE_OR_LINK") from None
    if len(data) > MAX_BYTES:
        raise Unreadable("FILE_LIMIT")
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    if len(lines) > MAX_ROWS:
        raise Unreadable("ROW_LIMIT")
    return lines


def shape(role, row):
    if role == "input":
        if (row.get("method") == "POST" and row.get("url") == "/v1/responses"
                and isinstance(row.get("body"), dict)):
            return "request_shape_rows", False
        return "unclassified_rows", False
    response, error = row.get("response"), row.get("error")
    if not {"response", "error"} <= row.keys():
        return "unclassified_rows", False
    if role == "error" and response is None and isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, str) and code.strip():
            return "error_shape_rows", code == "batch_expired"
    if role == "output" and isinstance(response, dict) and error is None:
        body = response.get("body")
        if (type(response.get("status_code")) is int and response["status_code"] == 200
                and isinstance(body, dict) and body.get("status") == "completed"):
            return "completed_shape_rows", False
    return "unclassified_rows", False


SIGNAL_BUCKETS = (
    "completed_envelope_rows", "observed_http_failure_rows", "observed_incomplete_rows",
    "explicit_top_level_error_rows", "envelope_conflict_rows", "role_conflict_rows",
    "unclassified_rows", "malformed_rows",
)


def has_text(value):
    return isinstance(value, str) and bool(value.strip())


def structured_nested_error(value):
    # A code can be null. An empty object, bare string, or unrelated field is not sufficient.
    return (isinstance(value, dict) and has_text(value.get("message"))
            and (has_text(value.get("type")) or has_text(value.get("code"))))


def response_signal(role, row):
    unknown = ("unclassified_rows", False)
    conflict = ("envelope_conflict_rows", False)
    misplaced = ("role_conflict_rows", False)
    if not {"response", "error"} <= row.keys():
        return unknown
    response, top_error = row["response"], row["error"]
    if response is None:
        code = top_error.get("code") if isinstance(top_error, dict) else None
        if not has_text(code):
            return unknown
        return ("explicit_top_level_error_rows", code == "batch_expired") if role == "error" else misplaced
    if top_error is not None:
        return conflict
    if not isinstance(response, dict) or type(response.get("status_code")) is not int:
        return unknown
    status_code, body = response["status_code"], response.get("body")
    if not isinstance(body, dict):
        return unknown
    state, nested = body.get("status"), body.get("error")
    if 200 <= status_code < 300 and state in ("completed", "incomplete"):
        if nested is not None or (state == "completed" and body.get("incomplete_details") is not None):
            return conflict
        if body.get("object") not in (None, "response"):
            return unknown
        if role != "output":
            return misplaced
        return ("completed_envelope_rows" if state == "completed" else "observed_incomplete_rows", False)
    if 400 <= status_code <= 599:
        if state in ("completed", "incomplete") or body.get("incomplete_details") is not None:
            return conflict
        if state not in (None, "failed") or not structured_nested_error(nested):
            return unknown
        return ("observed_http_failure_rows", False) if role == "error" else misplaced
    return unknown


def file_report(role, number, path, dir_fd=None, include_signals=False):
    index = {"role": role, "file_number_within_role": number}
    if dir_fd is not None:
        index["expected_name"] = path  # Fixed program-owned basename, never a user path.
    try:
        lines = read_selected(path, dir_fd)
    except Unreadable as e:
        status = "MISSING" if str(e) == "MISSING_FILE" else "UNAVAILABLE"
        return {**index, "status": status, "reason": str(e)}
    if dir_fd is not None:
        index["zero_bytes"] = not lines  # Only an actual empty file produces zero lines.
    bins = dict.fromkeys(("request_shape_rows", "completed_shape_rows", "error_shape_rows",
                         "explicit_batch_expired_rows", "malformed_rows", "unclassified_rows"), 0)
    signal_counts = dict.fromkeys(SIGNAL_BUCKETS, 0) if include_signals and role != "input" else None
    signal_expiry = 0
    same = defaultdict(lambda: defaultdict(int))
    for line in lines:
        try:
            row = json.loads(line.decode("utf-8"), object_pairs_hook=unique,
                             parse_constant=nonfinite, parse_float=finite)
            cid = row.get("custom_id") if isinstance(row, dict) else None
            if not isinstance(cid, str) or not cid.strip() or len(cid) > 512:
                raise ValueError("missing row identity")
            canonical = json.dumps(row, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
            fingerprint = hashlib.sha256(canonical.encode("ascii")).digest()
        except (ValueError, UnicodeError, RecursionError):
            bins["malformed_rows"] += 1
            if signal_counts is not None:
                signal_counts["malformed_rows"] += 1
            continue
        if signal_counts is not None:
            signal, signal_expired = response_signal(role, row)
            signal_counts[signal] += 1
            signal_expiry += signal_expired
        same[cid][fingerprint] += 1
        key, explicit_expiry = shape(role, row)
        bins[key] += 1
        bins["explicit_batch_expired_rows"] += explicit_expiry
    repeated = sum(n - 1 for snapshots in same.values() for n in snapshots.values())
    clashes = [snapshots for snapshots in same.values() if len(snapshots) > 1]
    result = {**index, "status": "SCANNED", "rows_seen": len(lines), "shape_counts": bins,
              "within_this_file_only": {
                  "identical_repeat_rows": repeated,
                  "same_id_conflict_groups": len(clashes),
                  "rows_in_conflict_groups": sum(sum(s.values()) for s in clashes),
              }}
    if signal_counts is not None:
        result["response_signals"] = {"schema_version": 1, "exclusive_row_counts": signal_counts,
                                      "subsets": {"explicit_batch_expired_rows": signal_expiry}}
    return result


def cli_folder_report(folder, include_signals=False):
    if any(not hasattr(os, attr) for attr in ("O_DIRECTORY", "O_NOFOLLOW")):
        reason = "SAFE_FOLDER_READ_UNAVAILABLE"
    else:
        try:
            d = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            reason = "FOLDER_UNREADABLE_OR_LINK"
        else:
            try:
                return [file_report(role, 1, name, d, include_signals) for role, name in CLI_RESULT_NAMES]
            finally:
                os.close(d)
    return [{"role": role, "file_number_within_role": 1, "expected_name": name,
             "status": "UNAVAILABLE", "reason": reason} for role, name in CLI_RESULT_NAMES]


class BadMetadata(Exception):
    pass


def load_reported_metadata(path):
    if any(not hasattr(os, attr) for attr in ("O_NOFOLLOW", "O_NONBLOCK")):
        raise BadMetadata("SAFE_FILE_READ_UNAVAILABLE")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise BadMetadata("NOT_A_PLAIN_METADATA_FILE")
            if info.st_size > MAX_METADATA_BYTES:
                raise BadMetadata("METADATA_TOO_LARGE")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                blob = stream.read(MAX_METADATA_BYTES + 1)
        finally:
            os.close(fd)
    except OSError:
        raise BadMetadata("METADATA_UNREADABLE_OR_LINK") from None
    if len(blob) > MAX_METADATA_BYTES:
        raise BadMetadata("METADATA_TOO_LARGE")
    try:
        batch = json.loads(blob.decode("utf-8"), object_pairs_hook=unique,
                          parse_constant=nonfinite, parse_float=finite)
    except (ValueError, UnicodeError, RecursionError):
        raise BadMetadata("METADATA_NOT_VALID_JSON") from None
    if not isinstance(batch, dict) or batch.get("object") != "batch" or not usable_reference(batch.get("id")):
        raise BadMetadata("NOT_A_BATCH_OBJECT")

    raw_counts = batch.get("request_counts")
    counts = None
    if raw_counts is not None:
        if not isinstance(raw_counts, dict) or any(type(raw_counts.get(k)) is not int
                or not 0 <= raw_counts[k] <= 2**63 - 1 for k in COUNT_FIELDS):
            raise BadMetadata("INVALID_REPORTED_COUNTS")
        counts = {key: raw_counts[key] for key in COUNT_FIELDS}
        if counts["completed"] + counts["failed"] > counts["total"]:
            raise BadMetadata("INCONSISTENT_REPORTED_COUNTS")
    assigned = {}
    for role, _ in CLI_RESULT_NAMES:
        field = role + "_file_id"
        if field not in batch:
            assigned[role] = "NOT_REPORTED"
        elif batch[field] is None:
            assigned[role] = "NOT_ASSIGNED"
        elif usable_reference(batch[field]):
            assigned[role] = "ASSIGNED"
        else:
            raise BadMetadata(f"INVALID_{role.upper()}_FILE_REFERENCE")
    value = batch.get("status")
    if value is None:
        phase = "NOT_REPORTED"
    elif isinstance(value, str) and value in TERMINAL_REPORTED_STATES:
        phase = "TERMINAL_REPORTED"
    elif isinstance(value, str) and value in IN_PROGRESS_REPORTED_STATES:
        phase = "NONTERMINAL_REPORTED"
    else:
        phase = "UNRECOGNIZED"
    # Do not return or print a Batch ID, file IDs, arbitrary metadata values, or paths.
    return counts, assigned, phase


def usable_reference(value):
    return isinstance(value, str) and 1 <= len(value) <= 512 and not any(c.isspace() for c in value)


METADATA_ERRORS = {
    "SAFE_FILE_READ_UNAVAILABLE": "Safe local file reads are not supported here.",
    "NOT_A_PLAIN_METADATA_FILE": "Select a regular saved Batch JSON file, not a directory or linked file.",
    "METADATA_TOO_LARGE": "Use a saved Batch JSON object of at most 64,000 bytes.",
    "METADATA_UNREADABLE_OR_LINK": "Could not open the selected metadata file safely.",
    "METADATA_NOT_VALID_JSON": "The metadata is not one valid JSON object without duplicate keys.",
    "NOT_A_BATCH_OBJECT": "Expected a saved Batch object with object=batch and its ID.",
    "INVALID_REPORTED_COUNTS": "When present, request_counts must contain nonnegative integers for total, completed and failed.",
    "INCONSISTENT_REPORTED_COUNTS": "The supplied completed and failed counts exceed the reported total.",
    "INVALID_OUTPUT_FILE_REFERENCE": "The supplied output file reference must be a file ID or null.",
    "INVALID_ERROR_FILE_REFERENCE": "The supplied error file reference must be a file ID or null.",
}


def metadata_comparison(path, reports):
    try:
        counts, assigned, phase = load_reported_metadata(path)
    except BadMetadata as e:
        reason = str(e)
        return {"status": "UNAVAILABLE", "reason": reason, "message": METADATA_ERRORS[reason],
                "metadata_authenticated": False, "batch_source_confirmed": False}
    roles = []
    for file in reports:
        role = file["role"]
        key = "completed" if role == "output" else "failed"
        declared = assigned[role]
        local = file["status"]
        seen = file.get("rows_seen")  # Counts physical rows, not unique or successful requests.
        if local == "SCANNED":
            local = "ZERO_BYTES" if file["zero_bytes"] else "PRESENT_WITH_ROWS"
        if local == "UNAVAILABLE":
            presence = "LOCAL_FILE_UNAVAILABLE"
        elif declared == "NOT_REPORTED":
            presence = "FILE_ASSIGNMENT_NOT_REPORTED"
        elif local == "MISSING":
            presence = "ASSIGNED_BUT_LOCAL_FILE_MISSING" if declared == "ASSIGNED" else "NOT_ASSIGNED_AND_NOT_PRESENT"
        else:
            presence = "ASSIGNED_AND_PRESENT" if declared == "ASSIGNED" else "PRESENT_WITHOUT_REPORTED_ASSIGNMENT"
        reported = counts[key] if counts is not None else None
        comparison = "NOT_COMPARABLE"
        if phase != "TERMINAL_REPORTED":
            reason = "BATCH_STATE_NOT_CLEAR_OR_NOT_TERMINAL"
        elif declared != "ASSIGNED":
            reason = "NO_REPORTED_FILE_ASSIGNMENT"
        elif seen is None:
            reason = "LOCAL_ROW_COUNT_UNAVAILABLE"
        elif reported is None:
            reason = "REPORTED_REQUEST_COUNT_UNAVAILABLE"
        else:
            comparison = "RAW_ROW_COUNT_MATCH" if reported == seen else "RAW_ROW_COUNT_DIFFERS"
            reason = None
        roles.append({"role": role, "reported_file_assignment": declared, "local_file_state": local,
             "file_presence_comparison": presence, "local_rows_seen": seen,
             "reported_request_count_kind": key, "reported_request_count": reported,
             "count_comparison": comparison, "not_comparable_reason": reason})
    return {
        "status": "REPORTED_LOCAL_METADATA", "metadata_authenticated": False, "batch_source_confirmed": False,
        "reported_batch_state": phase,
        "comparison_basis": "REPORTED_REQUEST_COUNT_VS_LOCAL_PHYSICAL_ROWS_ONLY",
        "reported_request_counts": counts,
        "request_counts_status": "REPORTED" if counts is not None else "NOT_REPORTED",
        "roles": roles,
        "notes": [
            "Platform counts are what the supplied local record says, not verified or live data.",
            "This is a numerical comparison with local physical rows, including repeats and malformed rows. A match does not prove the files came from this batch, contain valid rows, or are complete.",
            "A difference, missing file or empty file is not proof a request failed or never ran. Check the original saved files; do not resubmit based on this comparison."
        ],
    }


TEXT_ROLES = {"input": "Input", "output": "Output", "error": "Error"}
TEXT_FILE_NAMES = {"output": "Output (output.jsonl)", "error": "Error (error.jsonl)"}
TEXT_FILE_ERRORS = {
    "SAFE_FILE_READ_UNAVAILABLE": "safe local reads are not supported here",
    "SAFE_FOLDER_READ_UNAVAILABLE": "safe folder reads are not supported here",
    "FOLDER_UNREADABLE_OR_LINK": "the selected folder could not be opened safely",
    "FILE_UNREADABLE_OR_LINK": "the file could not be opened safely",
    "NOT_A_REGULAR_FILE": "not a regular file",
    "LINKED_FILE_REFUSED": "linked file was not read",
    "FILE_LIMIT": "above the per-file byte limit",
    "ROW_LIMIT": "above the per-file row limit",
}
TEXT_PRESENCE = {
    "ASSIGNED_BUT_LOCAL_FILE_MISSING": "The saved record reports a file for this role, but it is missing locally.",
    "NOT_ASSIGNED_AND_NOT_PRESENT": "The saved record reports no file for this role, and none was found locally.",
    "PRESENT_WITHOUT_REPORTED_ASSIGNMENT": "A local file exists even though the saved record reports no file for this role.",
    "FILE_ASSIGNMENT_NOT_REPORTED": "The saved record does not say whether a file was assigned for this role.",
}
TEXT_NO_COMPARISON = {
    "BATCH_STATE_NOT_CLEAR_OR_NOT_TERMINAL": "the saved batch state is unknown or not terminal",
    "NO_REPORTED_FILE_ASSIGNMENT": "the saved record does not report an assigned file for this role",
    "LOCAL_ROW_COUNT_UNAVAILABLE": "no local row count is available",
    "REPORTED_REQUEST_COUNT_UNAVAILABLE": "no platform number was supplied",
}


def text_number(value):
    return f"{value:,}" if type(value) is int and value >= 0 else "unavailable"


def text_rows(value):
    if type(value) is not int or value < 0:
        return "row count unavailable"
    return text_number(value) + (" raw row" if value == 1 else " raw rows")


def text_next_step(metadata, files):
    local_only = "This preview only reports local files; it cannot determine batch source or completeness."
    if metadata is None:
        if len(files) == len(CLI_RESULT_NAMES) and all(
            f["status"] == "MISSING" and "expected_name" in f for f in files
        ):
            return ("No result files were found here. "
                    "Check the original download folder for output.jsonl or error.jsonl.")
        return f"No saved Batch record was selected. Check the original download if needed. {local_only}"
    if metadata["status"] != "REPORTED_LOCAL_METADATA":
        return f"Could not use the selected saved Batch record. Check the original saved record. {local_only}"

    roles = {f["role"]: f for f in metadata["roles"]}
    error, output = roles["error"], roles["output"]
    missing = "ASSIGNED_BUT_LOCAL_FILE_MISSING"
    if error["file_presence_comparison"] == missing:
        if output["file_presence_comparison"] == missing:
            return ("The saved Batch record lists both result files, but neither was found here. "
                    "Check the original download folder for both files.")
        return ("The saved Batch record lists an error file, but it was not found here. "
                "Check the original download folder for that file.")
    if output["file_presence_comparison"] == missing:
        return ("The saved Batch record lists an output file, but it was not found here. "
                "Check the original download folder for that file.")
    if error["local_file_state"] == "UNAVAILABLE" or output["local_file_state"] == "UNAVAILABLE":
        return ("At least one result file could not be read safely. Check the original downloaded files; "
                "an unreadable file is not necessarily missing.")
    if error["reported_file_assignment"] == "NOT_ASSIGNED":
        if error["local_file_state"] == "MISSING":
            return ("The saved Batch record lists no error file. Its absence here is not evidence of a lost file.")
        return ("The saved Batch record lists no error file, but one is present locally. "
                "Check the original download before treating it as part of this batch.")
    if error["reported_file_assignment"] == "NOT_REPORTED":
        return ("The saved Batch record does not say whether there was an error file. "
                "Check the original download; this does not establish whether a file is missing from the export.")
    if error["local_file_state"] == "ZERO_BYTES" or output["local_file_state"] == "ZERO_BYTES":
        if error["local_file_state"] == output["local_file_state"] == "ZERO_BYTES":
            label = "Both result files are"
        else:
            label = "The error file is" if error["local_file_state"] == "ZERO_BYTES" else "The output file is"
        return f"{label} present but empty, not missing. Check the original download for the saved contents."
    if all(f["count_comparison"] == "RAW_ROW_COUNT_MATCH" for f in (error, output)):
        return ("The file line counts match the saved numbers only. "
                "Check the original download for source and completeness; matching counts prove neither.")
    if any(f["count_comparison"] == "RAW_ROW_COUNT_DIFFERS" for f in (error, output)):
        return ("At least one file line count differs from the saved number. "
                "Compare the original files with the saved Batch record; a difference does not show a job failed.")
    return ("The files and saved Batch record cannot establish source or completeness. "
            "Check the original download and saved Batch record together.")


def summarize_text(result):
    # Render only fixed phrases and numeric values; do not print raw file paths or values from JSON.
    lines = [text_next_step(result.get("batch_metadata_comparison"), result["files"])]
    for file in result["files"]:
        role = file["role"]
        role_name = TEXT_ROLES[role]
        file_number = text_number(file.get("file_number_within_role"))
        label = TEXT_FILE_NAMES[role] if "expected_name" in file else f"{role_name} file {file_number}"
        state = file["status"]
        if state == "MISSING":
            file_summary = "missing."
        elif state == "UNAVAILABLE":
            reason = TEXT_FILE_ERRORS.get(file.get("reason"), "no local row count is available")
            file_summary = f"not read: {reason}."
        elif file.get("rows_seen") == 0:
            file_summary = "present, empty (0 bytes; 0 rows)."
        else:
            file_summary = f"read {text_rows(file.get('rows_seen'))}."
        lines.append(f"{label}: {file_summary}")
        signals = file.get("response_signals")
        if signals is not None:
            c = signals["exclusive_row_counts"]
            unknown = sum(c[k] for k in ("unclassified_rows", "malformed_rows", "envelope_conflict_rows", "role_conflict_rows"))
            lines.append(
                f"  Observed response rows: HTTP error {text_number(c['observed_http_failure_rows'])}; "
                f"incomplete {text_number(c['observed_incomplete_rows'])}; unknown or conflicting {text_number(unknown)}."
            )
            if c["completed_envelope_rows"] or c["explicit_top_level_error_rows"]:
                expired = signals["subsets"]["explicit_batch_expired_rows"]
                lines.append(
                    f"  Other observations: marked completed {text_number(c['completed_envelope_rows'])}; "
                    f"top-level error {text_number(c['explicit_top_level_error_rows'])} "
                    f"(including {text_number(expired)} marked expired)."
                )
    if "response_signals_note" not in result:
        lines.append("Use --response-signals to show HTTP failure, incomplete, and unknown response shapes.")
    else:
        lines.append("An HTTP error does not say what happened to the job. Incomplete is not completed or failed.")
    metadata = result.get("batch_metadata_comparison")
    if metadata is not None and metadata["status"] == "UNAVAILABLE":
        reason = METADATA_ERRORS.get(metadata.get("reason"), "Could not use the supplied saved Batch record.")
        lines.append(f"Saved platform counts unavailable. {reason}")
    elif metadata is not None:
        counts = metadata.get("reported_request_counts")
        if counts is None:
            lines.append("Saved platform counts (unverified): not reported.")
        else:
            lines.append(f"Saved platform counts (unverified): total {text_number(counts['total'])}; "
                         f"completed {text_number(counts['completed'])}; failed {text_number(counts['failed'])}.")
        for f in metadata["roles"]:
            role = f["role"]
            kind = "completed" if role == "output" else "failed"
            count = f.get("reported_request_count")
            reported = "platform count unavailable" if count is None else f"reported {text_number(count)} {kind}"
            local = "local row count unavailable" if f.get("local_rows_seen") is None else f"local {text_rows(f['local_rows_seen'])}"
            comparison = f["count_comparison"]
            if comparison == "RAW_ROW_COUNT_DIFFERS":
                meaning = "different numbers"
            elif comparison == "RAW_ROW_COUNT_MATCH":
                meaning = "same number only"
            else:
                why = TEXT_NO_COMPARISON.get(f.get("not_comparable_reason"), "not enough information")
                meaning = f"not comparable: {why}"
            lines.append(f"  {TEXT_ROLES[role]}: {reported}; {local}. ({meaning})")
            presence = TEXT_PRESENCE.get(f.get("file_presence_comparison"))
            if presence:
                lines.append(f"    {presence}")
        lines.append("The numbers compare physical rows, not matched jobs. Even a match does not prove source, valid rows, or completeness.")
    lines.append("Source unconfirmed. No files written. Do not resubmit based on this preview.")
    return "\n".join(lines)


class PreviewArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        argv = sys.argv[1:]
        signal_mode = any(arg == "--response-signals" or arg.startswith("--response-signals=") for arg in argv)
        text_mode = "--format=text" in argv or any(argv[i:i+2] == ["--format", "text"] for i in range(len(argv)))
        if ((signal_mode or text_mode) and
             (message.startswith("unrecognized arguments:") or "ignored explicit argument" in message)
                or message.startswith("argument --format:")):
            # argparse may echo unknown argument values, including private paths.
            message = "invalid preview arguments; use --help for the supported options"
        super().error(message)


def main():
    p = PreviewArgumentParser(description=__doc__, allow_abbrev=False)
    for role in ROLES:
        p.add_argument("--" + role, type=Path, action="append", default=[],
                       metavar="LOCAL_JSONL", help=f"one saved {role} file (repeatable)")
    p.add_argument("--folder", type=Path, metavar="LOCAL_RESULT_FOLDER",
                   help="read only output.jsonl and error.jsonl from an existing CLI result folder")
    p.add_argument("--batch-metadata", type=Path, metavar="LOCAL_BATCH_JSON",
                   help="optionally compare reported counts from an explicit, unverified saved Batch object; requires --folder")
    p.add_argument("--response-signals", action="store_true",
                   help="add versioned, read-only response envelope row counts")
    p.add_argument("--format", choices=("json", "text"), default="json",
                   help="output format: JSON by default, or a readable text summary")
    a = p.parse_args()
    if a.batch_metadata is not None and a.folder is None:
        p.error("--batch-metadata requires --folder")
    n = sum(len(getattr(a, role)) for role in ROLES)
    if a.folder is not None:
        if n:
            p.error("choose --folder or individual file options, not both")
        reports = cli_folder_report(a.folder, a.response_signals)
    else:
        if not 1 <= n <= MAX_FILES:
            p.error(f"supply --folder or 1 to {MAX_FILES} local files")
        reports = [file_report(role, i, path, include_signals=a.response_signals)
                   for role in ROLES for i, path in enumerate(getattr(a, role), 1)]
    result = {
        "mode": "UNCONFIRMED_FILE_PREVIEW",
        "source_status": "UNCONFIRMED",
        "joined_to_target_batch": False,
        "retry_advice": False,
        "files_written": 0,
        "files": reports,
        "notes": [
            "Counts describe row shapes in each supplied file, not unique jobs, verified results, a batch or its completeness.",
            "Repeat and conflict counts are within one file and may overlap shape counts; expiry rows are a subset of error rows.",
            "A file from the wrong batch can have the same counts. This preview cannot elevate source status, check bills or recommend resubmission."
        ] + ([
            "Missing means the expected filename is absent. A zero-byte file is present, but has no rows. Neither proves batch completeness."
        ] if a.folder is not None else []),
    }
    unavailable = any(f["status"] == "UNAVAILABLE" for f in reports)
    missing_all = all(f["status"] == "MISSING" for f in reports)
    if a.response_signals:
        result["response_signals_note"] = (
            "Use response_signals.exclusive_row_counts for the opt-in envelope view. The legacy shape_counts are unchanged; "
            "these two views are not additive. Expiry is a subset of its top-level error count. HTTP failures are transport "
            "observations, not business outcomes. Incomplete is neither success nor failure. Do not resubmit based on these counts."
        )
    bad_metadata = False
    if a.batch_metadata is not None:
        result["batch_metadata_comparison"] = metadata_comparison(a.batch_metadata, reports)
        bad_metadata = result["batch_metadata_comparison"]["status"] == "UNAVAILABLE"
    print(summarize_text(result) if a.format == "text" else json.dumps(result, indent=2))
    return 2 if unavailable or missing_all or bad_metadata else 0


if __name__ == "__main__":
    raise SystemExit(main())
