#!/usr/bin/env python3
"""Read-only normalized-field and exact URL-map inspection; no keys or receipts."""
import argparse
from collections import Counter
import csv
from io import StringIO
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit

from batchcheck import GateFailure, InputSnapshot, read_limited, require, token
from observe import assess


def url(value):
    try:
        u=urlsplit(value)
        return (u.scheme.lower() in ("http","https") and bool(u.hostname) and u.username is None
                and u.password is None and not any(ch.isspace() or ord(ch)<32 for ch in value))
    except (TypeError,ValueError):
        return False


def sidecar(path,columns,role):
    r=csv.DictReader(StringIO(read_limited(path).decode("utf-8-sig"),newline=""),strict=True)
    require(tuple(r.fieldnames or ())==columns,"SIDECAR_BAD_HEADER",input=role,field="header",expected=list(columns))
    out,bad=[],[]
    for row in r:
        require(None not in row and None not in row.values(),"SIDECAR_BAD_ROW",input=role,line=r.line_num)
        if url(row["request_url"]):
            out.append(row)
        else:
            bad.append((r.line_num,row.get("item_id")))
    return out,bad


def withhold_observations(obs, affected=None):
    # A source conflict is not evidence of failure, but never give an
    # affirmative retention hint for a success that the map can't attribute.
    select=lambda item: affected is None or item in affected
    blocked=[r for r in obs["visible_successful_attempts"] if select(r["item_id"])]
    obs["visible_successful_attempts"]=[r for r in obs["visible_successful_attempts"] if not select(r["item_id"])]
    obs["unattributed_successful_attempts"]=[
        dict(row,suggested_handling="VERIFY_REQUEST_SOURCE_BEFORE_RETENTION") for row in blocked]
    for record in obs["items"]:
        if select(record["item_id"]) and record["visible_successful_attempts"]:
            record["observed_state"]="SOURCE_CHECK_REQUIRED"
            record["visible_successful_attempts"]=0
    obs["withheld_retention_scope"]="all" if affected is None else "specific_items"


def check_mapping(ns,plan,obs):
    if ns.request_map is None:
        require(ns.requested_urls is None,"REQUEST_MAP_REQUIRED",input="request_map")
        return "ID_AND_REFERENCE_ONLY"
    rows,bad_map=sidecar(ns.request_map,("request_url","item_id","input_ref"),"request_map")
    raw,bad_list=sidecar(ns.requested_urls,("request_url",),"requested_urls") if ns.requested_urls else (None,[])
    flags=obs["findings"]
    known={r["item_id"] for r in plan}
    affected=set()
    unassignable=False

    def issue(reason,message,field,items=None,**detail):
        nonlocal unassignable
        linked=set(items or ()) & known
        if linked:
            affected.update(linked)
        else:
            unassignable=True
        flags.append(dict(code=reason,field=field,message=message,item_id=next(iter(linked)) if len(linked)==1 else None,
                          related_item_ids=sorted(linked),severity="HOLD",**detail))

    for line,item in bad_map:
        issue("SIDECAR_BAD_URL","The map has an invalid original URL; check this row's source before retaining anything.",
              "request_url",[item],input="request_map",line=line)
    for line,_ in bad_list:
        issue("SIDECAR_BAD_URL","The original URL list contains an invalid URL and does not identify which item owns it.",
              "request_url",input="requested_urls",line=line)

    mapped=Counter(r["request_url"] for r in rows)
    items=Counter(r["item_id"] for r in rows)
    duplicate_urls={u for u,n in mapped.items() if n>1}
    if duplicate_urls:
        linked=[r["item_id"] for r in rows if r["request_url"] in duplicate_urls]
        issue("DUPLICATE_MAPPED_URL","The exact requested URL is repeated in the private URL map.",
              "request_url",linked)
    if any(n>1 for n in items.values()):
        issue("DUPLICATE_MAPPED_ITEM","Each mapped item ID must identify one exact requested URL.",
              "item_id",[x for x,n in items.items() if n>1])
    malformed=[r for r in rows if not token(r["item_id"]) or not token(r["input_ref"])]
    if malformed:
        issue("BAD_MAP_ID_OR_REFERENCE","A map row has an invalid item_id or input_ref.",
              "item_id/input_ref",[r["item_id"] for r in malformed])
    actual=Counter((r["item_id"],r["input_ref"]) for r in rows)
    expected=Counter((r["item_id"],r["input_ref"]) for r in plan)
    if actual!=expected:
        issue("MAP_MANIFEST_MISMATCH","The map's item_id/input_ref pairs do not match the manifest.",
              "item_id/input_ref",[k for k,_ in ((actual-expected)+(expected-actual))])
    if raw is not None:
        originals=Counter(r["request_url"] for r in raw)
        if mapped!=originals:
            urls={u for u in mapped if mapped[u]!=originals[u]}
            linked={r["item_id"] for r in rows if r["request_url"] in urls}
            # Use only URL-side discrepancies to attribute this mismatch.
            # An earlier item/ref error cannot explain an unrelated extra URL.
            # Each unambiguous expected item can explain at most one slot.
            expected_per_item=Counter(r["item_id"] for r in plan)
            malformed_per_item=Counter(k for _,k in bad_map)
            invalid_known_slots={k for k,n in malformed_per_item.items()
                                 if n==1 and expected_per_item[k]==1 and not items[k]}
            mapped_excess=mapped-originals
            known_mapped=Counter(r["request_url"] for r in rows
                                 if expected_per_item[r["item_id"]]==1
                                 and items[r["item_id"]]==1 and not malformed_per_item[r["item_id"]])
            known_url_slots=sum(min(n,known_mapped[u]) for u,n in mapped_excess.items())
            raw_without_any_map=sum(n for u,n in originals.items() if u not in mapped)
            unresolved=max(0,raw_without_any_map-known_url_slots-len(invalid_known_slots))
            issue("EXACT_URL_MISMATCH",
                  "The exact original URL list differs from the map. Check claimed item attribution against original evidence.",
                  "request_url",None if unresolved else (linked | invalid_known_slots),
                  unattributed_original_rows=unresolved)
    if unassignable or affected:
        withhold_observations(obs,None if unassignable else affected)
    return "EXACT_ORIGINAL_URL_COMPARISON" if raw is not None else "MAP_TO_MANIFEST_ONLY"


def run(ns):
    o=dict(report_version="0.2",mode="PREFLIGHT",receipt_verified=False,retry_review_items=[],
           execution_authorized=False,performed_actions=0,mapping_proves_per_item_identity=False,
           note="Preflight reads fields and comparisons only. READY is not receipt verification, completion, or permission to retry.")
    try:
        pair=InputSnapshot(ns).parse((ns.batch,ns.source))
        obs=assess(*pair)
        o["observations"]=obs
        o["mapping_scope"]=check_mapping(ns,pair[0],obs)
        blockers=sum(x["severity"]=="HOLD" for x in obs["findings"])
        o.update(status="HOLD" if blockers else "READY_FOR_ATTESTATION",blockers=blockers)
    except GateFailure as e:
        if "observations" in o and (ns.request_map is not None or ns.requested_urls is not None):
            withhold_observations(o["observations"])
        o.update(status="HOLD",reason=str(e),location=e.location)
    except (OSError,UnicodeError,ValueError,TypeError,AttributeError,csv.Error,RecursionError):
        if "observations" in o and (ns.request_map is not None or ns.requested_urls is not None):
            withhold_observations(o["observations"])
        o.update(status="HOLD",reason="INPUT_MALFORMED")
    return (2 if o["status"]=="HOLD" else 0),o


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--format",choices=("csv","jsonl"),required=True)
    p.add_argument("--batch",required=True);p.add_argument("--source",required=True)
    p.add_argument("--manifest",required=True,type=Path);p.add_argument("--attempts",required=True,type=Path)
    p.add_argument("--request-map",type=Path,help="Optional local CSV mapping exact request_url to item_id,input_ref")
    p.add_argument("--requested-urls",type=Path,help="Optional original exact request_url CSV (requires map)")
    p.add_argument("--text",action="store_true",help="Print a short human-readable report instead of JSON")
    a=p.parse_args();code,o=run(a)
    if a.text:
        print("PREFLIGHT",o["status"]+"; receipt not checked; do not retry")
        if "reason" in o:
            print(o["reason"],json.dumps(o.get("location",{}),ensure_ascii=False))
        obs=o.get("observations",{})
        for x in obs.get("findings",[]):
            subject=f" ({x['item_id']})" if x.get("item_id") else ""
            print(f"{x['severity']} {x['field']}{subject}: {x['message']}")
        if obs.get("unattributed_successful_attempts"):
            print(f"Source attribution needs checking before retention: {len(obs['unattributed_successful_attempts'])}")
        print(f"Reported successful attempts worth retaining for review: {len(obs.get('visible_successful_attempts',[]))}")
    else:
        print(json.dumps(o,indent=2,ensure_ascii=False))
    return code


if __name__=="__main__": sys.exit(main())
