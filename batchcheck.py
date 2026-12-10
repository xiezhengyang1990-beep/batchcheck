#!/usr/bin/env python3
"""Offline batch evidence gate; only emits a review report, never executes jobs."""
import argparse
from collections import defaultdict
import csv
from hashlib import sha256
import hmac
from io import StringIO
import json
from pathlib import Path
import re
import sys

import decision_core as core
from observe import assess

DIGEST=re.compile("[a-f0-9]{64}")
IDENT=core.IDENT
PAYLOAD_KEYS={"schema","scope","key_id","batch_id","source_id","seal_id","closure","manifest_sha256","attempt_sha256",
              "request_rows","attempt_rows","terminal_facts"}
CSV_FIELDS=("batch_id","source_id")
JSON_STATUS={"FINISHED":"succeeded","ERROR":"failed","IN_PROGRESS":"running"}
JSON_RETRY={"TRANSIENT":"yes","PERMANENT":"no","UNSPECIFIED":""}
MAX_KEY_FILE_BYTES=1024
ROOT_KEYS={"schema","scope","key_id","secret_hex"}
LEGACY_DEMO_KEY_SHA256="544003d1221eeb5f4f37e6869a77e538921694ab7552e11ce3698c3c77ad04fc"


class GateFailure(Exception):
    def __init__(self, reason, **location):
        super().__init__(reason)
        self.location=location


def require(cond, reason, **location):
    if not cond:
        raise GateFailure(reason, **location)


def unique(pairs):
    obj={}
    for k,v in pairs:
        require(k not in obj,"DUPLICATE_JSON_KEY")
        obj[k]=v
    return obj


def invalid_constant(_):
    raise GateFailure("INVALID_JSON_CONSTANT")


def decode(blob):
    return json.loads(blob,object_pairs_hook=unique,parse_constant=invalid_constant)


def stable_json(payload):
    return json.dumps(payload,ensure_ascii=False,separators=(",",":"),sort_keys=True,allow_nan=False).encode()


def read_limited(path,limit=core.MAX_BYTES):
    require(path is not None,"MISSING_FILE")
    require(path.is_file(),"MISSING_FILE")
    with path.open("rb") as f:
        data=f.read(limit+1)
    require(len(data)<=limit,"INPUT_TOO_LARGE")
    return data


def token(x):
    return isinstance(x,str) and IDENT.fullmatch(x) is not None


def integer(x):
    return type(x) is int and 0 <= x < 10**9


def digest(blob): return sha256(blob).hexdigest()


def trust_root(path,mode):
    require(path is not None,"TRUST_ROOT_REQUIRED")
    raw=read_limited(path,MAX_KEY_FILE_BYTES)
    plain=raw.decode("ascii").strip()
    if DIGEST.fullmatch(plain):
        # Disallow the known legacy demo key even in the old naked-hex format.
        key=bytes.fromhex(plain)
        require(digest(key)!=LEGACY_DEMO_KEY_SHA256,"DEMO_TRUST_ROOT_REJECTED")
        raise GateFailure("TRUST_ROOT_MALFORMED")
    try:
        root=decode(raw)
    except (UnicodeError,ValueError):
        raise GateFailure("TRUST_ROOT_MALFORMED") from None
    require(isinstance(root,dict) and set(root)==ROOT_KEYS and type(root["schema"]) is int
            and root["schema"]==1 and token(root["key_id"]) and isinstance(root["secret_hex"],str)
            and DIGEST.fullmatch(root["secret_hex"]),"TRUST_ROOT_MALFORMED")
    secret=bytes.fromhex(root["secret_hex"])
    require(digest(secret)!=LEGACY_DEMO_KEY_SHA256,"DEMO_TRUST_ROOT_REJECTED")
    require(len(set(secret))>1,"TRUST_ROOT_MALFORMED")
    if mode=="OPERATOR":
        require(root["scope"]!="DEMO" and not root["key_id"].lower().startswith(("demo-","synthetic-")),
                "DEMO_TRUST_ROOT_REJECTED")
    require(root["scope"]==mode,"TRUST_ROOT_SCOPE_INVALID")
    return root["key_id"],secret


def verify_receipt(paths,key_file,expect,plan,ledger,mode):
    require(bool(paths),"RECEIPT_REQUIRED")
    key_id,secret=trust_root(key_file,mode)
    require(len(paths)<=4,"RECEIPT_CONFLICT")
    received=[decode(read_limited(p)) for p in paths]
    require(len({stable_json(r) for r in received})==1,"RECEIPT_CONFLICT")
    r=received[0]
    require(isinstance(r,dict) and set(r)=={"payload","hmac_sha256"},"RECEIPT_MALFORMED")
    payload,signature=r["payload"],r["hmac_sha256"]
    require(isinstance(payload,dict) and set(payload)==PAYLOAD_KEYS
            and type(payload["schema"]) is int and payload["schema"]==3
            and isinstance(signature,str) and DIGEST.fullmatch(signature),"RECEIPT_MALFORMED")
    if mode=="OPERATOR":
        require(payload["scope"]!="DEMO","DEMO_RECEIPT_REJECTED")
    require(payload["scope"]==mode,"RECEIPT_SCOPE_INVALID")
    require(payload["key_id"]==key_id,"RECEIPT_KEY_ID_MISMATCH")
    # Hashes authenticate no source on their own. A provisioned key and the
    # separately supplied expected cohort are required before checking them.
    mac=hmac.new(secret,stable_json(payload),sha256).hexdigest()
    require(hmac.compare_digest(signature,mac),"RECEIPT_MAC_INVALID")
    require(all(token(payload.get(k)) for k in ("batch_id","source_id","seal_id")), "BATCH_IDENTITY_REQUIRED")
    require((payload["batch_id"],payload["source_id"])==expect[:2],"BATCH_OR_SOURCE_MISMATCH")
    require(payload["seal_id"]==expect[2],"SEAL_ID_MISMATCH")
    require(payload["closure"]=="TERMINAL","TERMINAL_CONFIRMATION_REQUIRED")
    require(payload["manifest_sha256"]==digest(plan),"MANIFEST_HASH_MISMATCH")
    require(payload["attempt_sha256"]==digest(ledger),"LEDGER_HASH_MISMATCH")
    return payload


def identity(batch,source,expect):
    require(token(batch) and token(source),"BATCH_IDENTITY_REQUIRED")
    require((batch,source)==expect[:2],"BATCH_OR_SOURCE_MISMATCH")


def keep(out,row):
    require(len(out)<core.MAX_ROWS,"INPUT_TOO_LARGE")
    require(token(row["item_id"]),"INPUT_MALFORMED",field="item_id")
    require(token(row["input_ref"]),"INPUT_MALFORMED",field="input_ref")
    if "attempt_id" in row:
        require(token(row["attempt_id"]),"INPUT_MALFORMED",field="attempt_id")
    out.append(row)


def parse_csv(blob,columns,expect):
    r=csv.DictReader(StringIO(blob.decode("utf-8-sig"),newline=""),strict=True)
    headers=tuple(r.fieldnames or ())
    require(set(CSV_FIELDS)<=set(headers),"BATCH_IDENTITY_REQUIRED")
    require(headers==CSV_FIELDS+columns,"INPUT_MALFORMED",field="header",expected=list(CSV_FIELDS+columns))
    rows=[]
    for row in r:
        require(None not in row and None not in row.values(),"INPUT_MALFORMED",line=r.line_num,field="column_count")
        identity(row["batch_id"],row["source_id"],expect)
        keep(rows,{k:row[k] for k in columns})
    return rows


def json_lines(blob):
    for line in blob.decode("utf-8-sig").splitlines():
        if line.strip():
            yield decode(line)


def shaped(obj,keys):
    require(isinstance(obj,dict),"INPUT_MALFORMED",field="json_object",expected=list(keys))
    require(set(obj)==set(keys),"INPUT_MALFORMED",field="json_object",
            missing_fields=[k for k in keys if k not in obj],
            unexpected_field_count=len(set(obj)-set(keys)),expected=list(keys))
    return obj


def grouped_plan(blob,expect):
    records=[]
    for line in json_lines(blob):
        shaped(line,("queue","tasks"))
        q=line["queue"]
        require(isinstance(q,dict),"BATCH_IDENTITY_REQUIRED")
        identity(q.get("run_id"),q.get("producer"),expect)
        shaped(q,("run_id","producer","label"))
        require(token(q["label"]) and isinstance(line["tasks"],list) and line["tasks"],"INPUT_MALFORMED")
        for task in line["tasks"]:
            shaped(task,("token","input"))
            shaped(task["input"],("fingerprint",))
            keep(records,{"item_id":task["token"],"input_ref":task["input"]["fingerprint"]})
    return records


def grouped_ledger(blob,expect):
    records=[]
    for line in json_lines(blob):
        shaped(line,("context","job","timeline"))
        ctx=line["context"]
        require(isinstance(ctx,dict),"BATCH_IDENTITY_REQUIRED")
        identity(ctx.get("run"),ctx.get("engine"),expect)
        shaped(ctx,("run","engine"))
        job=shaped(line["job"],("name","input_fingerprint"))
        require(isinstance(line["timeline"],list) and line["timeline"],"INPUT_MALFORMED")
        for event in line["timeline"]:
            shaped(event,("try","result","operator"))
            attempt=shaped(event["try"],("token","position"))
            result=shaped(event["result"],("verdict","delivered"))
            hint=shaped(event["operator"],("disposition","code"))
            require(integer(attempt["position"]),"INPUT_MALFORMED",field="timeline.try.position")
            require(integer(result["delivered"]),"INPUT_MALFORMED",field="timeline.result.delivered")
            require(isinstance(hint["code"],str),"INPUT_MALFORMED",field="timeline.operator.code")
            require(isinstance(hint["disposition"],str),"INPUT_MALFORMED",field="timeline.operator.disposition")
            require(isinstance(result["verdict"],str),"INPUT_MALFORMED",field="timeline.result.verdict")
            keep(records,dict(item_id=job["name"],input_ref=job["input_fingerprint"],
                       attempt_id=attempt["token"],sequence=str(attempt["position"]),
                       state=JSON_STATUS.get(result["verdict"],"unknown"),
                       output_count=str(result["delivered"]),
                       retry_hint=JSON_RETRY.get(hint["disposition"],""),error_code=hint["code"]))
    return records


def cross_check(plan,attempts,control):
    # The receipt comes from a separate controller. Neither its last-attempt
    # facts nor its counts are inferred from the last row in the export.
    ids={r["item_id"] for r in plan}
    require(len(ids)>0 and len(ids)==len(plan),"TERMINAL_FACT_MISMATCH")
    groups=defaultdict(list)
    for e in attempts: groups[e["item_id"]].append(e)
    facts=control["terminal_facts"]
    require(isinstance(facts,dict) and ids==groups.keys()==facts.keys()
            and integer(control["request_rows"]) and integer(control["attempt_rows"])
            and control["request_rows"]==len(plan) and control["attempt_rows"]==len(attempts),"TERMINAL_FACT_MISMATCH")
    for item,witness in facts.items():
        require(isinstance(witness,dict) and set(witness)=={"sequence","attempt_id","state","output_count"}
                and integer(witness["sequence"]) and witness["sequence"]>0 and token(witness["attempt_id"])
                and witness["state"] in ("succeeded","failed") and integer(witness["output_count"]),
                "TERMINAL_FACT_MISMATCH")
        for observed in groups[item]:
            require(core.POS_INT.fullmatch(observed["sequence"]),"TERMINAL_FACT_MISMATCH")
        sequence=max(int(e["sequence"]) for e in groups[item])
        last={(e["attempt_id"],e["state"],e["output_count"]) for e in groups[item] if int(e["sequence"])==sequence}
        require(sequence==witness["sequence"] and last=={(witness["attempt_id"],witness["state"],str(witness["output_count"]))},
                "TERMINAL_FACT_MISMATCH")


def block(reason,expect):
    return dict(schema=2,batch_id=expect[0],source_id=expect[1],seal_id=expect[2],
                status="HOLD",reason=reason,receipt_verified=False,
                retry_review_items=[],performed_actions=0,review_only=True,side_effects_verified=False)


class InputSnapshot:
    # The receipt verifier and observation lane share exactly the same bytes;
    # a mid-call change on disk can't substitute freshly read observations.
    def __init__(self,a):
        self.a=a
        self.raw=None
        self.pair=None

    def read(self):
        if self.raw is None:
            self.raw=(read_limited(self.a.manifest),read_limited(self.a.attempts))
        return self.raw

    def parse(self,expect):
        require(all(token(x) for x in expect[:2]),"BATCH_IDENTITY_REQUIRED")
        if self.pair is None:
            plan,ledger=self.read()
            funcs=[(parse_csv,(plan,core.MANIFEST,expect)),(parse_csv,(ledger,core.EVENT,expect))] if self.a.format=="csv" else [
                         (grouped_plan,(plan,expect)),(grouped_ledger,(ledger,expect))]
            records=[]
            for role,(fn,args) in zip(("manifest","attempts"),funcs):
                try:
                    records.append(fn(*args))
                except GateFailure as e:
                    e.location.setdefault("input",role)
                    raise
            self.pair=tuple(records)
        return self.pair


def evaluate(a,mode,snapshot=None):
    expect=(a.batch,a.source,a.seal)
    require(all(token(k) for k in expect),"BATCH_IDENTITY_REQUIRED")
    require(bool(a.receipt),"RECEIPT_REQUIRED")
    snapshot=InputSnapshot(a) if snapshot is None else snapshot
    plan,ledger=snapshot.read()
    control=verify_receipt(a.receipt,a.trust_root,expect,plan,ledger,mode)
    pair=snapshot.parse(expect)
    cross_check(*pair,control)
    result=core.reconcile(*pair)
    result.pop("source_verified",None) # signed receipt isn't proof of external side effects
    result.update(schema=2,batch_id=expect[0],source_id=expect[1],seal_id=expect[2],
                  receipt_verified=True,side_effects_verified=False,
                  retry_review_items=[x["item_id"] for x in result["items"] if x["status"]=="RETRY_REVIEW"])
    return result


def public_report(a,mode):
    # Only OPERATOR uses a neutral review taxonomy. The demo cannot produce a
    # machine-usable formal disposition or any populated retry-review list.
    expect=(a.batch,a.source,a.seal)
    snapshot=InputSnapshot(a)
    try:
        out=evaluate(a,mode,snapshot);code=0
    except GateFailure as e:
        out=block(str(e),(a.batch,a.source,a.seal));code=2
    except (OSError, UnicodeError, ValueError, TypeError, AttributeError, csv.Error, RecursionError):
        out=block("INPUT_MALFORMED",(a.batch,a.source,a.seal));code=2
    out.update(schema=3,mode=mode, report_version="0.2")
    out["receipt_gate"]=dict(status="VERIFIED" if out["receipt_verified"] else "HOLD",
                             reason=None if out["receipt_verified"] else out["reason"], execution_authorized=False)
    try:
        observations=assess(*snapshot.parse(expect))
    except GateFailure as e:
        observations=dict(inspection_status="UNAVAILABLE",reason=str(e),location=e.location,
                          action_authority=False,items=[],visible_successful_attempts=[],findings=[])
    except (OSError,UnicodeError,ValueError,TypeError,AttributeError,csv.Error,RecursionError):
        observations=dict(inspection_status="UNAVAILABLE",reason="INPUT_MALFORMED",
                          action_authority=False,items=[],visible_successful_attempts=[],findings=[])
    observations["sealed_snapshot_verified"]=out["receipt_verified"]
    out["observations"]=observations
    if mode=="DEMO":
        labels={"COMPLETE":"DEMO_COMPLETE","COMPLETE_EMPTY":"DEMO_EMPTY",
                "RETRY_REVIEW":"DEMO_TRANSIENT_EXAMPLE","HOLD":"DEMO_HOLD",
                "DO_NOT_RETRY":"DEMO_NO_ACTION_EXAMPLE"}
        for item in out.get("items",[]):
            item["status"]=labels[item["status"]]
        if "status" in out:
            out["status"]=labels[out["status"]]
        if "counts" in out:
            out["counts"]={labels[k]:v for k,v in out["counts"].items()}
        out.update(synthetic_only=True,production_usable=False,retry_review_items=[])
    return code,out


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--format",choices=("csv","jsonl"),required=True)
    p.add_argument("--batch",required=True);p.add_argument("--source",required=True);p.add_argument("--seal",required=True)
    p.add_argument("--manifest",required=True,type=Path);p.add_argument("--attempts",required=True,type=Path)
    p.add_argument("--receipt",type=Path,action="append",default=[]);p.add_argument("--trust-root",type=Path)
    a=p.parse_args()
    # This entry point intentionally provides no trust scope or demo switch.
    code,out=public_report(a,"OPERATOR")
    print(json.dumps(out,indent=2))
    return code


if __name__=="__main__":
    sys.exit(main())
