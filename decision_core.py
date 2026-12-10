#!/usr/bin/env python3
"""Internal decision engine. Invoke batchcheck.py to require signed evidence."""
import argparse
from collections import Counter, defaultdict
import csv
from io import StringIO
import re

MANIFEST=("item_id","input_ref")
EVENT=("item_id","input_ref","attempt_id","sequence","state","output_count","retry_hint","error_code")
TRANSIENT=frozenset({"TEMP_UNAVAILABLE","WORKER_TERMINATED"})
MAX_BYTES=2_000_000
MAX_ROWS=20_000
IDENT=re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:@-]{0,127}")
POS_INT=re.compile(r"[1-9][0-9]{0,8}")
NONNEG_INT=re.compile(r"(?:0|[1-9][0-9]{0,8})")


def load(path, columns):
    if not path.is_file():
        raise ValueError("expected a regular input file")
    with path.open("rb") as f:
        raw=f.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:
        raise ValueError("input file too large")
    reader=csv.DictReader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    if tuple(reader.fieldnames or ())!=columns:
        raise ValueError(f"expected exact CSV header: {','.join(columns)}")
    data=[]
    for row in reader:
        if None in row or None in row.values() or not IDENT.fullmatch(row["item_id"]):
            raise ValueError("malformed CSV row or item_id")
        if len(data)>=MAX_ROWS:
            raise ValueError("too many rows")
        data.append(row)
    return data


def classify(requests, raw_ledger):
    if not requests:
        return "HOLD","NOT_IN_MANIFEST"
    selected_refs={x["input_ref"] for x in requests}
    if len(selected_refs)>1:
        return "HOLD","CONFLICTING_INPUT_REFS"
    if len(requests)>1:
        return "HOLD","DUPLICATE_INPUT"
    input_ref=requests[0]["input_ref"]
    if not IDENT.fullmatch(input_ref):
        return "HOLD","UNKNOWN_INPUT_REF"
    if not raw_ledger:
        return "HOLD","NO_ATTEMPT"
    if any(row["input_ref"]!=input_ref for row in raw_ledger):
        return "HOLD","INPUT_REF_MISMATCH"
    snapshots=defaultdict(set)
    for row in raw_ledger:
        if not IDENT.fullmatch(row["attempt_id"]):
            return "HOLD","UNPROVEN_ATTEMPT_ID"
        snapshots[row["attempt_id"]].add(tuple(row[name] for name in EVENT))
    # Do not break a tie by row ordering or arbitrarily pick the last duplicate.
    if any(len(rows)!=1 for rows in snapshots.values()):
        return "HOLD","ATTEMPT_RECORD_CONFLICT"
    ledger=[dict(zip(EVENT,next(iter(values)))) for values in snapshots.values()]
    seqs=[r["sequence"] for r in ledger]
    if any(not POS_INT.fullmatch(s) for s in seqs) or len(set(seqs))!=len(seqs):
        return "HOLD","AMBIGUOUS_ATTEMPT_ORDER"
    ledger.sort(key=lambda r:int(r["sequence"]))
    if any(int(r["sequence"])!=n for n,r in enumerate(ledger,1)):
        return "HOLD","AMBIGUOUS_ATTEMPT_ORDER"
    latest=ledger[-1]
    if any(r["state"] not in {"succeeded","failed"} for r in ledger):
        return "HOLD","NONTERMINAL_OR_UNRECOGNIZED"
    if any(not NONNEG_INT.fullmatch(r["output_count"]) for r in ledger):
        return "HOLD","UNPROVEN_OUTPUT_COUNT"
    if any(r["state"]=="failed" and r["output_count"]!="0" for r in ledger):
        return "HOLD","FAILED_WITH_OUTPUT"
    successes=[r for r in ledger if r["state"]=="succeeded"]
    if successes:
        if len(successes)!=1 or latest["state"]!="succeeded":
            return "HOLD","PRIOR_SUCCESS_OR_MULTIPLE_SUCCESS"
        return ("COMPLETE","RESULT_PRESENT") if latest["output_count"]!="0" else ("COMPLETE_EMPTY","ZERO_OUTPUT_CONFIRMED")
    if latest["retry_hint"]=="no":
        return "DO_NOT_RETRY","PERMANENT_FAILURE"
    if all(r["retry_hint"]=="yes" and r["error_code"] in TRANSIENT for r in ledger):
        return "RETRY_REVIEW","EXPLICIT_TRANSIENT_FAILURE"
    return "HOLD","RETRY_EVIDENCE_INSUFFICIENT"


def reconcile(manifest, events):
    req=defaultdict(list); evt=defaultdict(list)
    for r in manifest: req[r["item_id"]].append(r)
    for r in events: evt[r["item_id"]].append(r)
    result=[]
    for key in sorted(req.keys()|evt.keys()):
        a,b=req[key],evt[key]
        state, reason=classify(a,b)
        fingerprints={tuple(r[f] for f in EVENT) for r in b}
        def show(values): return sorted(values)
        result.append(dict(item_id=key,status=state,reason=reason,
                           input_rows=len(a),input_refs=show({r["input_ref"] for r in a}),
                           attempt_rows=len(b),distinct_attempt_ids=len({r["attempt_id"] for r in b if r["attempt_id"]}),
                           exact_repeat_snapshots=len(b)-len(fingerprints),
                           evidence=[dict(zip(EVENT[1:], row[1:])) for row in sorted(fingerprints)]))
    return {"schema":1,"review_only":True,"performed_actions":0,"source_verified":False,
            "input_rows":len(manifest),"attempt_rows":len(events),"items":result,
            "counts":dict(sorted(Counter(r["status"] for r in result).items()))}


