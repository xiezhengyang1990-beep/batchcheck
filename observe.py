"""Describe rows and discrepancies without treating an unsigned export as authoritative."""
from collections import defaultdict

import decision_core as core


def assess(plan, ledger):
    requested, attempts = defaultdict(list), defaultdict(list)
    for row in plan:
        requested[row["item_id"]].append(row)
    for row in ledger:
        attempts[row["item_id"]].append(row)
    findings, items, visible = [], [], []

    def note(code, item, field, message, severity="HOLD", **details):
        findings.append(dict(code=code, item_id=item, field=field,
                             message=message, severity=severity, **details))

    if not plan:
        note("EMPTY_MANIFEST", None, "item_id", "No requested item rows; a header is not a request.")
    for item in sorted(requested.keys() | attempts.keys()):
        req, events = requested[item], attempts[item]
        if not req:
            note("ORPHAN_ATTEMPT", item, "item_id", "Attempt item ID has no exact manifest item.", row_count=len(events))
            continue
        refs = {r["input_ref"] for r in req}
        if len(req) != 1:
            note("CONFLICTING_REQUEST_REFS" if len(refs)>1 else "DUPLICATE_REQUEST",
                 item, "input_ref" if len(refs)>1 else "item_id",
                 "Exactly one manifest item and its matching input reference are required.", row_count=len(req))
        if not events:
            note("MISSING_ATTEMPT", item, "item_id",
                 "No attempt row observed for this exact item ID; not proof the job never ran.")
        if any(r["input_ref"] not in refs for r in events):
            note("INPUT_REFERENCE_MISMATCH", item, "input_ref",
                 "Attempt input_ref differs from the manifest; not a safe match.")
        groups=defaultdict(set)
        id_to_row={}
        for r in events:
            record=tuple(r[k] for k in core.EVENT)
            groups[r["attempt_id"]].add(record)
            id_to_row[record]=r
        duplicate=len(events)-len(id_to_row)
        if duplicate:
            note("EXACT_ATTEMPT_REPEAT", item, "attempt_id", "Identical snapshots were repeated, not extra attempts.",
                 severity="NOTE", duplicates=duplicate)
        ambiguous={k for k, v in groups.items() if len(v)>1}
        for k in sorted(ambiguous):
            note("ATTEMPT_RECORD_CONFLICT", item, "attempt_id",
                 "One attempt ID has disagreeing snapshots; do not treat its success as reliable.", attempt_id=k)
        sequence_ids=defaultdict(set)
        for r in id_to_row.values():
            if core.POS_INT.fullmatch(r["sequence"]):
                sequence_ids[int(r["sequence"])].add(r["attempt_id"])
        ambiguous_ord={n for n, ids in sequence_ids.items() if len(ids)>1}
        if ambiguous_ord:
            note("ATTEMPT_SEQUENCE_CONFLICT", item, "sequence", "Different attempts claim the same sequence.", sequences=sorted(ambiguous_ord))
        if sequence_ids and set(sequence_ids)!=set(range(1,len(sequence_ids)+1)):
            note("ATTEMPT_SEQUENCE_GAP", item, "sequence",
                 "Observed sequence is not contiguous from 1; prior evidence may be missing.")
        found=0
        for record in sorted(id_to_row):
            r=id_to_row[record]
            extra=dict(attempt_id=r["attempt_id"])
            state=r["state"]
            if state not in {"succeeded","failed","running"}:
                note("UNKNOWN_STATE", item, "state", "Use succeeded or failed for a terminal attempt; unknown is not failed.",**extra)
            if state=="running":
                note("NONTERMINAL_STATE", item, "state", "This row is still running, not a terminal attempt.",**extra)
            seq_ok=bool(core.POS_INT.fullmatch(r["sequence"]))
            if not seq_ok:
                note("INVALID_SEQUENCE", item, "sequence", "Supply a positive attempt ordinal known from its source.",**extra)
            valid_count=bool(core.NONNEG_INT.fullmatch(r["output_count"]))
            if state in {"succeeded","failed"} and not valid_count:
                note("UNPROVEN_OUTPUT_COUNT", item, "output_count", "Terminal output_count must be explicit; blank does not mean zero.",**extra)
            if state=="failed" and valid_count and r["output_count"]!="0":
                note("FAILED_WITH_DELIVERIES", item, "output_count", "Failed row declares deliveries; investigate instead of retrying.",**extra)
            if state=="failed":
                if r["retry_hint"] not in ("yes","no"):
                    note("RETRY_HINT_UNSPECIFIED", item, "retry_hint",
                         "Blank or unknown is not no. Use no for explicit refusal only; do not infer yes.",**extra)
                elif r["retry_hint"]=="yes" and r["error_code"] not in core.TRANSIENT:
                    note("UNSUPPORTED_RETRY_REASON", item, "error_code",
                         "A yes hint needs supported explicit transient evidence; do not choose a label by guess.",**extra)
            if (len(req)==1 and r["input_ref"] in refs and r["attempt_id"] not in ambiguous and seq_ok
                 and int(r["sequence"]) not in ambiguous_ord and state=="succeeded" and valid_count):
                visible.append(dict(item_id=item,input_ref=r["input_ref"],attempt_id=r["attempt_id"],
                                    sequence=int(r["sequence"]),declared_output_count=int(r["output_count"]),
                                    suggested_handling="RETAIN_ROW_FOR_REVIEW"))
                found+=1
        items.append(dict(item_id=item,manifest_rows=len(req),attempt_rows=len(events),
                          visible_successful_attempts=found,
                          observed_state="VISIBLE_SUCCESS_ROW" if found else
                                         "MISSING_ATTEMPT_ROW" if not events else "NO_UNAMBIGUOUS_SUCCESS_ROW"))
    return dict(inspection_status="PARSED",basis="UNVERIFIED_INPUT_ROWS",items=items,visible_successful_attempts=visible,
                findings=findings,action_authority=False,
                meaning="Visible success is a claim found in the supplied row, not independently verified delivery or a complete batch.")
