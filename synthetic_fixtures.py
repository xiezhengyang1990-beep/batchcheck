"""Build synthetic producer exports plus independent, hard-coded control-plane facts."""
import csv
from hashlib import sha256
import hmac
from io import StringIO
import json
from pathlib import Path
from secrets import token_bytes

ROOT=Path(__file__).resolve().parent
BATCH="fictional-run-042"
SEAL="terminal-seal-007"
PLAN=[("sample","ref-amber")]
ORDINARY=[("try-01",1,"failed",0,"yes","TEMP_UNAVAILABLE"),
          ("try-02",2,"succeeded",2,"","")]
ZERO=[("try-zero",1,"succeeded",0,"","")]
FAILED=[("try-failed",1,"failed",0,"yes","TEMP_UNAVAILABLE")]
CASE_NAMES=(
 "recovered_complete","recovered_tail_truncated","tail_with_recomputed_hash",
 "signed_short_log_controls_disagree","no_receipt","conflicting_receipts","wrong_signed_batch",
 "extra_event_other_batch","unsealed","signed_wrong_control_item","explicit_zero","confirmed_failure",
 "wrong_seal","tampered_manifest","untrusted_key","grouped_two_jobs",
 "mixed_source_same_id_and_ref","missing_source_identity",
 "receipt_unknown_scope","receipt_wrong_keyid","blank_source_claim",
)
# These facts model the controller, not the exporter. None of the facts below is
# calculated from the test export, from its last observed row, or by the checker.
NORMAL_FACT={"sequence":2,"attempt_id":"try-02","state":"succeeded","output_count":2}
ZERO_FACT={"sequence":1,"attempt_id":"try-zero","state":"succeeded","output_count":0}
FAILED_FACT={"sequence":1,"attempt_id":"try-failed","state":"failed","output_count":0}


def digest(x): return sha256(x).hexdigest()


def serialize(s): return (json.dumps(s,ensure_ascii=False,separators=(",",":"),sort_keys=True)+"\n").encode()


def csv_bytes(headers, rows):
    f=StringIO(newline="")
    w=csv.writer(f,lineterminator="\n")
    w.writerow(headers);w.writerows(rows);return f.getvalue().encode()


def emit(format, source, request_groups, jobs):
    if format=="csv":
        m=("batch_id","source_id","item_id","input_ref")
        a=("batch_id","source_id","item_id","input_ref","attempt_id","sequence","state","output_count","retry_hint","error_code")
        one=[(BATCH,source,item,ref) for group,requests in request_groups for item,ref in requests]
        two=[(batch_override or BATCH,source,item,ref,*attempt) for item,ref,attempts,batch_override in jobs for attempt in attempts]
        return csv_bytes(m,one), csv_bytes(a,two)
    one=[{"queue":{"run_id":BATCH,"producer":source,"label":group},
          "tasks":[{"token":k,"input":{"fingerprint":v}} for k,v in requests]}
          for group,requests in request_groups]
    outcome={"succeeded":"FINISHED","failed":"ERROR","running":"IN_PROGRESS"}
    hint={"yes":"TRANSIENT","no":"PERMANENT","":"UNSPECIFIED"}
    two=[{"context":{"run":override or BATCH,"engine":source},"job":{"name":item,"input_fingerprint":ref},
          "timeline":[{"try":{"token":try_id,"position":sequence},"result":{"verdict":outcome[state],"delivered":count},
                       "operator":{"disposition":hint[retry],"code":error}}
                       for try_id,sequence,state,count,retry,error in events]}
           for item,ref,events,override in jobs]
    return b"".join(map(serialize,one)),b"".join(map(serialize,two))


def issue(payload,key):
    value=hmac.new(key, serialize(payload).strip(),sha256).hexdigest()
    return dict(payload=payload, hmac_sha256=value)


def make(root, format, case, *, scope, key, key_id):
    source="column-sim" if format=="csv" else "grouped-sim"
    dst=root/format/case;dst.mkdir(parents=True,exist_ok=False)
    plan=[("sample-group",PLAN)]
    events=ZERO if case=="explicit_zero" else FAILED if case=="confirmed_failure" else ORDINARY
    jobset=[("sample","ref-amber",events,None)]
    manifest,complete=emit(format,source,plan,jobset)
    external=ZERO_FACT if case=="explicit_zero" else FAILED_FACT if case=="confirmed_failure" else NORMAL_FACT
    facts={"sample":dict(external)}
    controlled_events=1 if case in ("explicit_zero","confirmed_failure") else 2
    controlled_requests=1
    receipt_batch=BATCH
    receipt_seal=SEAL
    receipt_outcome="TERMINAL"
    if case in ("recovered_tail_truncated","tail_with_recomputed_hash","signed_short_log_controls_disagree"):
        _, ledger=emit(format,source,plan,[("sample","ref-amber",ORDINARY[:1],None)])
    elif case=="extra_event_other_batch":
        _, ledger=emit(format,source,plan,[*jobset,("sample","ref-amber",FAILED,"unrelated-run")])
    elif case=="grouped_two_jobs":
        plan=[("two-made-up-tasks",[("sample","ref-amber"),("second","ref-olive")])]
        jobset=[*jobset,("second","ref-olive",ZERO,None)]
        manifest,ledger=emit(format,source,plan,jobset)
        complete=ledger
        facts["second"]=dict(ZERO_FACT)
        controlled_requests=2;controlled_events=3
    else:
        ledger=complete
    if case in ("mixed_source_same_id_and_ref","missing_source_identity"):
        records=ledger.splitlines(keepends=True)
        if format=="csv":
            if case=="mixed_source_same_id_and_ref":
                ledger+=records[1].replace(source.encode(),b"another-source",1)
            else:
                ledger=ledger.replace(source.encode(),b"",1)
        elif case=="mixed_source_same_id_and_ref":
            ledger+=records[0].replace(source.encode(),b"another-source",1)
        else:
            ledger=ledger.replace(b'"engine":"'+source.encode()+b'"',b'"not_a_source":"unset"',1)
    if case=="wrong_signed_batch":
        receipt_batch="another-run"
    if case=="wrong_seal":
        receipt_seal="older-seal-006"
    if case=="unsealed":
        receipt_outcome="STILL_RUNNING"
    if case=="signed_wrong_control_item":
        facts["sample"]=dict(facts["sample"],output_count=9)
    bound_ledger=ledger if case in ("signed_short_log_controls_disagree","extra_event_other_batch","mixed_source_same_id_and_ref","missing_source_identity") else complete
    payload=dict(schema=3,scope="UNKNOWN" if case=="receipt_unknown_scope" else scope,
                 key_id="stranger-root" if case=="receipt_wrong_keyid" else key_id,
                 batch_id=receipt_batch, source_id="" if case=="blank_source_claim" else source, seal_id=receipt_seal,
                 closure=receipt_outcome, manifest_sha256=digest(manifest), attempt_sha256=digest(bound_ledger),
                 request_rows=controlled_requests, attempt_rows=controlled_events, terminal_facts=facts)
    signed=issue(payload,key)
    if case=="tail_with_recomputed_hash":
        # Export-side local recalc deliberately cannot recreate the authentication tag.
        signed["payload"]["attempt_sha256"]=digest(ledger)
    if case=="tampered_manifest":
        manifest=manifest.replace(b"ref-amber",b"ref-tampered")
    if case=="untrusted_key":
        (dst/"wrong-root.json").write_bytes(serialize(trust_blob(scope,key_id,token_bytes(32))))
    if case!="no_receipt":
        (dst/"receipt.json").write_bytes(serialize(signed))
    if case=="conflicting_receipts":
        (dst/"receipt-conflict.json").write_bytes(serialize(issue(dict(payload,closure="STILL_RUNNING"),key)))
    (dst/f"request.{format}").write_bytes(manifest)
    (dst/f"attempts.{format}").write_bytes(ledger)


def trust_blob(scope,key_id,key):
    return {"schema":1,"scope":scope,"key_id":key_id,"secret_hex":key.hex()}


def write(root,scope,*,key=None,key_id=None,cases=CASE_NAMES,formats=("csv","jsonl")):
    if scope not in ("DEMO","OPERATOR"):
        raise ValueError("expected synthetic test mode")
    root.mkdir(parents=True,exist_ok=True)
    if key is None: key=token_bytes(32)
    if key_id is None: key_id="demo-ephemeral" if scope=="DEMO" else "operator-ephemeral-fixture"
    trust_path=root/"trust.json"
    with open(trust_path,"x",opener=_private) as f:
        f.write(serialize(trust_blob(scope,key_id,key)).decode())
    for format in formats:
        for case in cases:
            make(root,format,case,scope=scope,key=key,key_id=key_id)
    return trust_path


def _private(path, flags):
    import os
    return os.open(path,flags,0o600)
