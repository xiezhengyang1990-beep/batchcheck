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
import time

ROLES = ("input", "output", "error")
CLI_RESULT_NAMES = (("output", "output.jsonl"), ("error", "error.jsonl"))
MAX_BYTES = 8_000_000
MAX_ROWS = 20_000
LARGE_MAX_BYTES = 16_000_000
LARGE_MAX_ROWS = 8_000
LARGE_MAX_LINE_BYTES = 262_144
LARGE_SCAN_SECONDS = 4.0  # Cooperative per-file deadline; not a hard timeout on a blocked OS read.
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


def read_selected(path, dir_fd=None, *, snapshot=None):
    if any(not hasattr(os, attr) for attr in ("O_NOFOLLOW", "O_NONBLOCK")):
        raise Unreadable("SAFE_FILE_READ_UNAVAILABLE")
    try:
        f = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
        try:
            info = os.fstat(f)
            if not stat.S_ISREG(info.st_mode):
                raise Unreadable("NOT_A_REGULAR_FILE")
            if (dir_fd is not None or snapshot is not None) and info.st_nlink != 1:
                raise Unreadable("LINKED_FILE_REFUSED")
            with os.fdopen(f, "rb", closefd=False) as stream:
                data = stream.read(MAX_BYTES + 1)
            if snapshot is not None and len(data) <= MAX_BYTES:
                if file_stamp(os.fstat(f)) != file_stamp(info) or len(data) != info.st_size:
                    raise Unreadable("FILE_CHANGED_DURING_COMPARISON")
                snapshot["file_identity"] = (info.st_dev, info.st_ino)
        finally:
            os.close(f)
    except NotImplementedError:
        if snapshot is None:
            raise
        raise Unreadable("SAFE_FILE_READ_UNAVAILABLE") from None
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


CHAT_SIGNAL_BUCKETS = (
    "generation_stop_rows", "length_limit_rows", "content_filter_rows", "explicit_refusal_rows",
    "tool_request_rows", "legacy_function_request_rows", "http_error_status_rows",
    "mixed_or_conflicting_rows", "unknown_rows", "outside_chat_choice_rows", "malformed_rows",
)
CHAT_FINISH = {"stop":"generation_stop_rows", "length":"length_limit_rows", "content_filter":"content_filter_rows",
               "tool_calls":"tool_request_rows", "function_call":"legacy_function_request_rows"}
CHAT_UNKNOWN = "unknown_rows"
CHAT_CONFLICT = "mixed_or_conflicting_rows"


def chat_function_shape(payload, argument_key):
    # Check types only. Even invalid JSON inside an opaque string can be a generated request.
    return isinstance(payload, dict) and has_text(payload.get("name")) and isinstance(payload.get(argument_key), str)


def chat_tool_shape(tool):
    if not isinstance(tool, dict) or not has_text(tool.get("id")):
        return False
    kind = tool.get("type")
    if kind == "function":
        return chat_function_shape(tool.get("function"), "arguments")
    if kind == "custom":
        return chat_function_shape(tool.get("custom"), "input")
    return False


def chat_choice_signal(choice):
    if not isinstance(choice, dict):
        return CHAT_UNKNOWN
    finish = choice.get("finish_reason")
    msg = choice.get("message")
    if not isinstance(finish, str) or finish not in CHAT_FINISH or not isinstance(msg, dict):
        return CHAT_UNKNOWN
    role = msg.get("role")
    if role is None:
        return CHAT_UNKNOWN
    if role != "assistant" or "delta" in choice:
        return CHAT_CONFLICT
    refusal, tools, function = msg.get("refusal"), msg.get("tool_calls"), msg.get("function_call")
    if refusal is not None and not isinstance(refusal, str):
        return CHAT_UNKNOWN
    if ((tools is not None and not isinstance(tools, list))
            or (function is not None and not isinstance(function, dict))):
        return CHAT_UNKNOWN
    tools_present, function_present = bool(tools), function is not None
    if tools_present and function_present:
        return CHAT_CONFLICT
    if has_text(refusal):
        return "explicit_refusal_rows" if finish == "stop" and not (tools_present or function_present) else CHAT_CONFLICT
    if (tools_present and finish != "tool_calls") or (function_present and finish != "function_call"):
        return CHAT_CONFLICT
    if finish == "tool_calls":
        if not tools_present or not all(chat_tool_shape(item) for item in tools):
            return CHAT_UNKNOWN
        # This is a request shaped like a tool request; never interpret or invoke the payload.
    if finish == "function_call" and not chat_function_shape(function, "arguments"):
        return CHAT_UNKNOWN
    return CHAT_FINISH[finish]


def chat_response_signal(role, row):
    if not {"response","error"} <= row.keys():
        return CHAT_UNKNOWN
    response = row["response"]
    if response is None:
        # A saved Batch error is outside choice analysis; it does not establish an HTTP status or endpoint.
        outer = row["error"]
        return "outside_chat_choice_rows" if isinstance(outer, dict) and has_text(outer.get("code")) else CHAT_UNKNOWN
    if not isinstance(response, dict) or type(response.get("status_code")) is not int:
        return CHAT_UNKNOWN
    status = response["status_code"]
    if 400 <= status <= 599:
        # Only the saved numeric transport status is observed, even if the payload is contradictory.
        return "http_error_status_rows"
    if not 200 <= status <= 299:
        return CHAT_UNKNOWN
    if row["error"] is not None:
        return CHAT_CONFLICT
    body = response.get("body")
    if not isinstance(body, dict):
        return CHAT_UNKNOWN
    endpoint_shape = body.get("object")
    if endpoint_shape != "chat.completion":
        return "outside_chat_choice_rows" if has_text(endpoint_shape) else CHAT_UNKNOWN
    if role != "output" or body.get("error") is not None or body.get("status") is not None:
        return CHAT_CONFLICT
    choices = body.get("choices")
    if not isinstance(choices, list) or not 1 <= len(choices) <= 128:
        return CHAT_UNKNOWN
    seen = set()
    labels = set()
    for choice in choices:
        index = choice.get("index") if isinstance(choice, dict) else None
        if type(index) is not int or index < 0:
            labels.add(CHAT_UNKNOWN)
            continue
        if index in seen:
            return CHAT_CONFLICT
        seen.add(index)
        labels.add(chat_choice_signal(choice))
    return next(iter(labels)) if len(labels) == 1 else CHAT_CONFLICT


def file_report(role, number, path, dir_fd=None, include_signals=False, include_chat=False,
                *, comparison_state=None):
    index = {"role": role, "file_number_within_role": number}
    if dir_fd is not None:
        index["expected_name"] = path  # Fixed program-owned basename, never a user path.
    try:
        lines = read_selected(path, dir_fd, snapshot=comparison_state)
    except Unreadable as e:
        status = "MISSING" if str(e) == "MISSING_FILE" else "UNAVAILABLE"
        return {**index, "status": status, "reason": str(e)}
    if dir_fd is not None:
        index["zero_bytes"] = not lines  # Only an actual empty file produces zero lines.
    return report_from_lines(role, index, lines, include_signals, include_chat,
                             comparison_state=comparison_state)


def comparison_envelope(role, row):
    if role == "input":
        url = row.get("url")
        return (row.get("method") == "POST" and isinstance(url, str) and url.startswith("/v1/")
                and len(url) > 4 and isinstance(row.get("body"), dict)
                and "response" not in row and "error" not in row)
    if "response" not in row or "error" not in row or {"method", "url", "body"} & row.keys():
        return False
    response, error = row["response"], row["error"]
    if isinstance(response, dict) and error is None:
        status = response.get("status_code")
        return type(status) is int and 100 <= status <= 599
    return (response is None and isinstance(error, dict)
            and isinstance(error.get("code"), str) and bool(error["code"].strip()))


def report_from_lines(role, index, lines, include_signals, include_chat=False, *, comparison_state=None):
    bins = dict.fromkeys(("request_shape_rows", "completed_shape_rows", "error_shape_rows",
                         "explicit_batch_expired_rows", "malformed_rows", "unclassified_rows"), 0)
    signal_counts = dict.fromkeys(SIGNAL_BUCKETS, 0) if include_signals and role != "input" else None
    signal_expiry = 0
    chat_counts = dict.fromkeys(CHAT_SIGNAL_BUCKETS, 0) if include_chat and role != "input" else None
    same = defaultdict(lambda: defaultdict(int))
    # BEGIN live comparison only
    unsuitable = 0
    # END live comparison only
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
            if chat_counts is not None:
                chat_counts["malformed_rows"] += 1
            continue
        if chat_counts is not None:
            chat_counts[chat_response_signal(role, row)] += 1
        if signal_counts is not None:
            signal, signal_expired = response_signal(role, row)
            signal_counts[signal] += 1
            signal_expiry += signal_expired
        # BEGIN live comparison only
        if comparison_state is not None and not comparison_envelope(role, row):
            unsuitable += 1
        # END live comparison only
        same[cid][fingerprint] += 1
        key, explicit_expiry = shape(role, row)
        bins[key] += 1
        bins["explicit_batch_expired_rows"] += explicit_expiry
    # BEGIN live comparison only
    if comparison_state is not None:
        comparison_state["invalid_rows"] = unsuitable + bins["malformed_rows"]
        if not comparison_state["invalid_rows"]:
            comparison_state["counts"] = {cid: sum(parts.values()) for cid, parts in same.items()}
    # END live comparison only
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
    if chat_counts is not None:
        result["chat_signals"] = {"schema_version": 1, "exclusive_row_counts": chat_counts}
    return result


def compare_local_ids(states, reports):
    result_roles = {r["role"] for r in reports} - {"input"}
    omitted = [role for role in ("output", "error") if role not in result_roles]
    unconfirmed = {
        "scope": "SELECTED_LOCAL_FILES_ONLY",
        "not_supplied": omitted,
        "note": "These counts neither confirm batch origin or completeness nor authorize retry."
    }
    unavailable = [r["role"] for r in reports if r["status"] != "SCANNED"]
    invalid = {r["role"]: states[r["role"]]["invalid_rows"] for r in reports
               if r["role"] not in unavailable and states[r["role"]]["invalid_rows"]}
    if unavailable or invalid:
        return {**unconfirmed, "status": "NOT_COMPARED", "reason": "FILE_UNAVAILABLE_OR_INVALID_ROWS",
                "unavailable_roles": unavailable, "invalid_rows_by_role": invalid}
    if len({state["file_identity"] for state in states.values()}) != len(states):
        return {**unconfirmed, "status": "NOT_COMPARED", "reason": "SAME_FILE_IN_MULTIPLE_ROLES"}
    if not states["input"]["counts"]:
        return {**unconfirmed, "status": "NOT_COMPARED", "reason": "EMPTY_REQUEST_FILE"}
    request = states["input"]["counts"]
    output = states["output"]["counts"] if "output" in result_roles else {}
    error = states["error"]["counts"] if "error" in result_roles else {}
    observed = output.keys() | error.keys()
    return {**unconfirmed, "status": "LOCAL_IDS_COMPARED",
            "distinct_request_ids": len(request),
            "request_ids_observed": len(request.keys() & observed),
            "request_ids_not_observed": len(request.keys() - observed),
            "observed_ids_not_in_request_file": len(observed - request.keys()),
            "ids_observed_in_both_result_files": len(output.keys() & error.keys()) if not omitted else None,
            "repeated_ids_by_role": {role: sum(count > 1 for count in state["counts"].values())
                                     for role, state in states.items()}}


class LargeScanStopped(Exception):
    pass


class LargeLines:
    """A one-use bounded iterator for the existing aggregate reducer."""
    def __init__(self, stream, deadline, clock):
        self.stream = stream
        self.deadline, self.clock = deadline, clock
        self.n = 0
        self.bytes_seen = 0
        self.final_line_terminated = None

    def __len__(self):
        return self.n  # The reducer calls this only once it has exhausted the iterator.

    def __iter__(self):
        while True:
            if self.clock() >= self.deadline:
                raise LargeScanStopped("LARGE_TIME_LIMIT")
            allowance = min(LARGE_MAX_LINE_BYTES, LARGE_MAX_BYTES - self.bytes_seen)
            raw = self.stream.readline(allowance + 1)
            if self.clock() >= self.deadline:
                raise LargeScanStopped("LARGE_TIME_LIMIT")
            if not raw:
                return
            if len(raw) > allowance:
                reason = "LARGE_FILE_BYTE_LIMIT" if allowance < LARGE_MAX_LINE_BYTES else "LARGE_LINE_BYTE_LIMIT"
                raise LargeScanStopped(reason)
            self.bytes_seen += len(raw)
            self.n += 1
            if self.n > LARGE_MAX_ROWS:
                raise LargeScanStopped("LARGE_ROW_LIMIT")
            self.final_line_terminated = raw.endswith(b"\n")
            yield raw[:-1] if self.final_line_terminated else raw


def file_stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


LARGE_NO_COUNTS = "No full-file preview was produced. No partial counts are shown."
LARGE_END_COUNTS = "Reached the end of this file. These are observed file lines, not proof of a complete batch."


def large_stopped(index, reason, status="UNAVAILABLE"):
    return {**index, "status": status, "reason": reason,
            "large_file_scan": {"status": "NO_FULL_FILE_PREVIEW", "coverage_note": LARGE_NO_COUNTS}}


def large_file_report(role, number, path, dir_fd=None, include_signals=False, include_chat=False, clock=time.monotonic):
    index = {"role":role,"file_number_within_role":number}
    if dir_fd is not None:
        index["expected_name"] = path  # The caller passes only a fixed basename in folder mode.
    if any(not hasattr(os, n) for n in ("O_NOFOLLOW","O_NONBLOCK")):
        return large_stopped(index, "SAFE_FILE_READ_UNAVAILABLE")
    deadline = clock() + LARGE_SCAN_SECONDS
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    except FileNotFoundError:
        if dir_fd is not None:
            return large_stopped(index, "MISSING_FILE", status="MISSING")
        return large_stopped(index, "FILE_UNREADABLE_OR_LINK")
    except OSError:
        return large_stopped(index, "FILE_UNREADABLE_OR_LINK")
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            return large_stopped(index, "LARGE_NON_PLAIN_FILE")
        if before.st_size > LARGE_MAX_BYTES:
            return large_stopped(index, "LARGE_FILE_BYTE_LIMIT")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            lines = LargeLines(stream, deadline, clock)
            result = report_from_lines(role, index, lines, include_signals, include_chat)
        if clock() >= deadline:
            return large_stopped(index, "LARGE_TIME_LIMIT")
        if file_stamp(os.fstat(fd)) != file_stamp(before) or lines.bytes_seen != before.st_size:
            return large_stopped(index, "LARGE_FILE_CHANGED")
    except LargeScanStopped as e:
        return large_stopped(index, str(e))  # Discard all accumulated row counts for this file.
    except OSError:
        return large_stopped(index, "FILE_UNREADABLE_OR_LINK")
    finally:
        os.close(fd)
    if dir_fd is not None:
        result["zero_bytes"] = not len(lines)  # Needed by the existing metadata comparison.
    warnings = []
    if lines.final_line_terminated is False:
        warnings.append("FINAL_LINE_WITHOUT_NEWLINE")
    if result["shape_counts"]["malformed_rows"]:
        warnings.append("MALFORMED_ROWS_PRESENT")
    result["large_file_scan"] = {"status":"EOF_REACHED","read_bytes":lines.bytes_seen,
                                 "final_line_terminated":lines.final_line_terminated,
                                 "warnings":warnings, "coverage_note":LARGE_END_COUNTS}
    return result


def cli_folder_report(folder, include_signals=False, large_file=False, include_chat=False):
    if any(not hasattr(os, attr) for attr in ("O_DIRECTORY", "O_NOFOLLOW")):
        reason = "SAFE_FOLDER_READ_UNAVAILABLE"
    else:
        try:
            d = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            reason = "FOLDER_UNREADABLE_OR_LINK"
        else:
            try:
                scan_file = large_file_report if large_file else file_report
                return [scan_file(role, 1, name, d, include_signals, include_chat) for role, name in CLI_RESULT_NAMES]
            finally:
                os.close(d)
    if large_file:
        return [large_stopped({"role":role,"file_number_within_role":1,"expected_name":name}, reason)
                for role, name in CLI_RESULT_NAMES]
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
LARGE_FILE_ERRORS = {
    "LARGE_FILE_BYTE_LIMIT": "file exceeds 16,000,000 bytes",
    "LARGE_ROW_LIMIT": "file exceeds 8,000 lines",
    "LARGE_LINE_BYTE_LIMIT": "one line exceeds 262,144 bytes including its newline",
    "LARGE_TIME_LIMIT": "the 4-second scan budget was reached",
    "LARGE_NON_PLAIN_FILE": "not a regular single-link file",
    "LARGE_FILE_CHANGED": "the file changed while being read",
}
LARGE_FILE_WARNINGS = {
    "FINAL_LINE_WITHOUT_NEWLINE": "The final line has no newline; that alone does not prove truncation.",
    "MALFORMED_ROWS_PRESENT": "Some lines were malformed; they are counted as lines, not as completed results.",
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
    if result.get("large_file_preview") and any(
        f.get("reason") in LARGE_FILE_ERRORS and f["status"] == "UNAVAILABLE" for f in result["files"]
    ):
        lines[0] = "A result file could not be fully previewed. See its reason below; no partial counts are shown."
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
            if "large_file_scan" in file:
                reason = LARGE_FILE_ERRORS.get(file.get("reason"), reason)
                file_summary = f"no full-file preview: {reason}. No partial counts are shown."
            else:
                file_summary = f"not read: {reason}."
        elif file.get("rows_seen") == 0:
            file_summary = "present, empty (0 bytes; 0 rows)."
        else:
            file_summary = f"read {text_rows(file.get('rows_seen'))}."
        lines.append(f"{label}: {file_summary}")
        if "large_file_scan" in file and state == "SCANNED":
            lines.append(f"  {LARGE_END_COUNTS}")
            for warning in file["large_file_scan"]["warnings"]:
                if warning in LARGE_FILE_WARNINGS:
                    lines.append(f"  {LARGE_FILE_WARNINGS[warning]}")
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
        chat = file.get("chat_signals")
        if chat is not None:
            c = chat["exclusive_row_counts"]
            lines.extend((
                f"  Chat result lines: generation stopped {text_number(c['generation_stop_rows'])}; "
                f"length limit {text_number(c['length_limit_rows'])}; content filter {text_number(c['content_filter_rows'])}; "
                f"explicit refusal {text_number(c['explicit_refusal_rows'])}.",
                f"  Chat call requests: tools {text_number(c['tool_request_rows'])}; "
                f"legacy function {text_number(c['legacy_function_request_rows'])}. "
                f"Saved HTTP 4xx/5xx rows: {text_number(c['http_error_status_rows'])}.",
                f"  Other rows: mixed or conflicting {text_number(c['mixed_or_conflicting_rows'])}; "
                f"unknown {text_number(c['unknown_rows'])}; outside Chat choices {text_number(c['outside_chat_choice_rows'])}; "
                f"malformed {text_number(c['malformed_rows'])}.",
            ))
    if "response_signals_note" in result:
        lines.append("An HTTP error does not say what happened to the job. Incomplete is not completed or failed.")
    elif "chat_signals_note" not in result:
        lines.append("Use --response-signals to show HTTP failure, incomplete, and unknown response shapes.")
    if "chat_signals_note" in result:
        lines.append("Chat and Responses counts are separate views of the same lines; do not add them.")
        lines.append("A generation stop is not a completed job. A call request does not show that a tool or function ran. "
                     "An HTTP error is not a Chat choice or a job outcome.")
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
    # BEGIN live comparison only
    comparison = result.get("local_request_id_comparison")
    if comparison is not None:
        omitted = ", ".join(comparison["not_supplied"])
        if omitted:
            lines.append(f"Result file not supplied: {omitted}. Its rows are unknown.")
        if comparison["status"] == "NOT_COMPARED":
            reason = {
                "FILE_UNAVAILABLE_OR_INVALID_ROWS": "a file could not be read safely or had rows without a clear file role and ID",
                "SAME_FILE_IN_MULTIPLE_ROLES": "the same local file was selected for more than one role",
                "EMPTY_REQUEST_FILE": "the request file has no rows",
            }[comparison["reason"]]
            lines.append(f"Local request ID comparison not shown: {reason}. No partial match counts are shown.")
        else:
            c = comparison
            lines.append(f"Local request IDs: {c['distinct_request_ids']} distinct in the request file; "
                         f"{c['request_ids_observed']} seen in supplied results; "
                         f"{c['request_ids_not_observed']} not seen in supplied results.")
            lines.append(f"Distinct result IDs not in the request file: {c['observed_ids_not_in_request_file']}.")
            if not omitted:
                lines.append(f"Distinct IDs in both result files: {c['ids_observed_in_both_result_files']}.")
            repeated = ", ".join(f"{role} {count}" for role, count in c["repeated_ids_by_role"].items())
            lines.append(f"Distinct IDs repeated inside each supplied file: {repeated}.")
            lines.append("A matching ID does not prove file origin, job success, or batch completeness.")
    # END live comparison only
    lines.append("Source unconfirmed. No files written. Do not resubmit based on this preview.")
    return "\n".join(lines)


class PreviewArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        argv = sys.argv[1:]
        signal_mode = any(arg == "--response-signals" or arg.startswith("--response-signals=") for arg in argv)
        text_mode = "--format=text" in argv or any(argv[i:i+2] == ["--format", "text"] for i in range(len(argv)))
        large_mode = any(arg == "--large-file" or arg.startswith("--large-file=") for arg in argv)
        chat_mode = any(arg == "--chat-signals" or arg.startswith("--chat-signals=") for arg in argv)
        compare_mode = any(arg == "--compare-request-ids" or arg.startswith("--compare-request-ids=") for arg in argv)
        if ((signal_mode or text_mode or large_mode or chat_mode or compare_mode) and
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
    # The preview option is documented in the README; keep the legacy help/usage stable.
    p.add_argument("--large-file", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--chat-signals", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--compare-request-ids", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args()
    if a.compare_request_ids and (
        a.folder is not None or a.large_file or len(a.input) != 1
        or not (a.output or a.error) or len(a.output) > 1 or len(a.error) > 1
    ):
        p.error("--compare-request-ids needs one --input and one --output and/or one --error, without --folder or --large-file")
    states = {role: {} for role in ROLES if getattr(a, role)} if a.compare_request_ids else {}
    if a.chat_signals and a.input:
        p.error("--chat-signals only reads result files; omit --input")
    if a.batch_metadata is not None and a.folder is None:
        p.error("--batch-metadata requires --folder")
    n = sum(len(getattr(a, role)) for role in ROLES)
    if a.folder is not None:
        if n:
            p.error("choose --folder or individual file options, not both")
        reports = cli_folder_report(a.folder, a.response_signals, a.large_file, a.chat_signals)
    else:
        if a.large_file and (n != 1 or a.input):
            p.error("--large-file needs --folder or exactly one --output or --error")
        if not 1 <= n <= MAX_FILES:
            p.error(f"supply --folder or 1 to {MAX_FILES} local files")
        scan_file = large_file_report if a.large_file else file_report
        reports = [scan_file(role, i, path, include_signals=a.response_signals, include_chat=a.chat_signals,
                             **({"comparison_state": states[role]} if a.compare_request_ids else {}))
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
    if a.large_file:
        result["large_file_preview"] = {
            "max_bytes_per_file":LARGE_MAX_BYTES,"max_line_bytes_including_newline":LARGE_MAX_LINE_BYTES,
            "max_lines_per_file":LARGE_MAX_ROWS,"cooperative_scan_seconds_per_file":LARGE_SCAN_SECONDS,
            "batch_completeness":"NOT_ASSESSED",
            "note":"Limits are per file. For a refused file no partial counts are reported; another file can still have local observations."
        }
    unavailable = any(f["status"] == "UNAVAILABLE" for f in reports)
    missing_all = all(f["status"] == "MISSING" for f in reports)
    if a.response_signals:
        result["response_signals_note"] = (
            "Use response_signals.exclusive_row_counts for the opt-in envelope view. The legacy shape_counts are unchanged; "
            "these two views are not additive. Expiry is a subset of its top-level error count. HTTP failures are transport "
            "observations, not business outcomes. Incomplete is neither success nor failure. Do not resubmit based on these counts."
        )
    if a.chat_signals:
        result["chat_signals_note"] = (
            "Counts apply once per physical result line, not unique requests. Chat and Responses are separate views; "
            "do not add them. Saved HTTP 4xx/5xx status is an envelope observation, not a Chat choice or job outcome. "
            "A generation stop proves no business outcome, and a call request does not show that it ran."
        )
    bad_metadata = False
    if a.batch_metadata is not None:
        result["batch_metadata_comparison"] = metadata_comparison(a.batch_metadata, reports)
        bad_metadata = result["batch_metadata_comparison"]["status"] == "UNAVAILABLE"
    comparison_failed = False
    if a.compare_request_ids:
        result["local_request_id_comparison"] = compare_local_ids(states, reports)
        comparison_failed = result["local_request_id_comparison"]["status"] == "NOT_COMPARED"
    print(summarize_text(result) if a.format == "text" else json.dumps(result, indent=2))
    return 2 if unavailable or missing_all or bad_metadata or comparison_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
