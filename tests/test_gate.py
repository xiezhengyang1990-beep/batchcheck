"""Synthetic-only integration checks, including OPERATOR and DEMO separation."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from synthetic_fixtures import BATCH,SEAL,write,serialize,trust_blob  # source fixture utilities, not classifying code

SOURCES={"csv":"column-sim","jsonl":"grouped-sim"}
CHECKS={
 "recovered_complete":("COMPLETE","RESULT_PRESENT"),
 "recovered_tail_truncated":("HOLD","LEDGER_HASH_MISMATCH"),
 "tail_with_recomputed_hash":("HOLD","RECEIPT_MAC_INVALID"),
 "signed_short_log_controls_disagree":("HOLD","TERMINAL_FACT_MISMATCH"),
 "no_receipt":("HOLD","RECEIPT_REQUIRED"),
 "conflicting_receipts":("HOLD","RECEIPT_CONFLICT"),
 "wrong_signed_batch":("HOLD","BATCH_OR_SOURCE_MISMATCH"),
 "extra_event_other_batch":("HOLD","BATCH_OR_SOURCE_MISMATCH"),
 "unsealed":("HOLD","TERMINAL_CONFIRMATION_REQUIRED"),
 "signed_wrong_control_item":("HOLD","TERMINAL_FACT_MISMATCH"),
 "explicit_zero":("COMPLETE_EMPTY","ZERO_OUTPUT_CONFIRMED"),
 "confirmed_failure":("RETRY_REVIEW","EXPLICIT_TRANSIENT_FAILURE"),
 "wrong_seal":("HOLD","SEAL_ID_MISMATCH"),
 "tampered_manifest":("HOLD","MANIFEST_HASH_MISMATCH"),
 "untrusted_key":("HOLD","RECEIPT_MAC_INVALID"),
 "grouped_two_jobs":("COMPLETE","RESULT_PRESENT"),
 "mixed_source_same_id_and_ref":("HOLD","BATCH_OR_SOURCE_MISMATCH"),
 "missing_source_identity":("HOLD","BATCH_IDENTITY_REQUIRED"),
 "receipt_unknown_scope":("HOLD","RECEIPT_SCOPE_INVALID"),
 "receipt_wrong_keyid":("HOLD","RECEIPT_KEY_ID_MISMATCH"),
 "blank_source_claim":("HOLD","BATCH_IDENTITY_REQUIRED"),
}


def gate(ROOT_DATA,fmt,case,options=None):
    options=options or {}
    p=ROOT_DATA/fmt/case
    args=[sys.executable,"-B",str(ROOT/"batchcheck.py"),"--format",fmt,"--batch",options.get("batch",BATCH),
          "--source",options.get("source",SOURCES[fmt]),"--seal",options.get("seal",SEAL),
          "--manifest",str(p/f"request.{fmt}"),"--attempts",str(p/f"attempts.{fmt}")]
    if case!="no_receipt":
        args+=["--receipt",str(p/"receipt.json")]
    if case=="conflicting_receipts":
        args+=["--receipt",str(p/"receipt-conflict.json")]
    if options.get("root",True):
        trust=p/"wrong-root.json" if case=="untrusted_key" else options.get("path",ROOT_DATA/"trust.json")
        args+=["--trust-root",str(trust)]
    r=subprocess.run(args,check=False,capture_output=True,text=True,timeout=6)
    return r.returncode,json.loads(r.stdout)


def check(code,out,status,reason):
    subject=out if status=="HOLD" else out["items"][0]
    assert (subject["status"],subject["reason"])==(status,reason),out
    assert out["mode"]=="OPERATOR" and out["performed_actions"]==0 and out["review_only"]
    assert out["retry_review_items"]==(["sample"] if status=="RETRY_REVIEW" else [])
    assert code==(2 if status=="HOLD" else 0),out


def main(legacy_key):
    with TemporaryDirectory(prefix="batchcheck-v3-synthetic-") as t:
        d=Path(t)
        operator=d/"operator";write(operator,"OPERATOR")
        demo=d/"demo";write(demo,"DEMO",cases=("confirmed_failure",))
        tests=[]
        def case(label, *args, expected):
            code,out=gate(*args)
            check(code,out,*expected)
            tests.append(dict(case=label,result=out.get("status") or out["items"][0]["status"],reason=expected[1]))
        for f in SOURCES:
            for name,expect in CHECKS.items():
                case(f+":"+name,operator,f,name,expected=expect)
            case(f+":no-trust-root",operator,f,"confirmed_failure",{"root":False},expected=("HOLD","TRUST_ROOT_REQUIRED"))
            case(f+":empty source arg",operator,f,"confirmed_failure",{"source":""},expected=("HOLD","BATCH_IDENTITY_REQUIRED"))
            case(f+":wrong batch arg",operator,f,"confirmed_failure",{"batch":"some-other-batch"},expected=("HOLD","BATCH_OR_SOURCE_MISMATCH"))
            case(f+":demo key to formal",demo,f,"confirmed_failure",expected=("HOLD","DEMO_TRUST_ROOT_REJECTED"))
            # Relabel the trust file but keep its signing bytes, so this proves
            # the receipt's DEMO scope is checked too, not merely the CLI name.
            old=json.loads((demo/"trust.json").read_text())
            changed=d/"relabelled-fake-demo.json"
            changed.write_bytes(serialize(trust_blob("OPERATOR","operator-mislabel",bytes.fromhex(old["secret_hex"]))))
            case(f+":demo proof to formal with relabelled root",demo,f,"confirmed_failure",{"path":changed},
                 expected=("HOLD","DEMO_RECEIPT_REJECTED"))
            p=subprocess.run([sys.executable,"-B",str(ROOT/"demo.py"),"--format",f],
                             capture_output=True,text=True,check=True,timeout=10)
            report=json.loads(p.stdout)
            assert report["mode"]=="DEMO/SYNTHETIC" and not report["production_usable"]
            assert report["retry_review_items"]==[] and report["performed_actions"]==0
            assert all(x["demo_outcome"].startswith("DEMO_") for x in report["fictional_cases"])
            assert "RETRY_REVIEW" not in p.stdout
            assert any(x["demo_outcome"]=="DEMO_TRANSIENT_EXAMPLE" for x in report["fictional_cases"])
            tests.append(dict(case=f+":explicit-demo-output",result="DEMO",reason="NO_FORMAL_RECOMMENDATION"))
        legacy_verified=0
        if legacy_key:
            case("legacy raw known demo key to ordinary CLI",operator,"csv","confirmed_failure",{"path":legacy_key},
                 expected=("HOLD","DEMO_TRUST_ROOT_REJECTED"))
            renamed=d/"supplied-operator-material.txt"
            renamed.write_bytes(legacy_key.read_bytes())
            case("legacy copied renamed demo key to ordinary CLI",operator,"csv","confirmed_failure",{"path":renamed},
                 expected=("HOLD","DEMO_TRUST_ROOT_REJECTED"))
            # This simulation signs both the formal-looking root and formal-looking
            # receipt with the old demo key; the byte fingerprint must still refuse it.
            k=bytes.fromhex(legacy_key.read_text().strip())
            wrap=d/"legacy-wrapped"
            write(wrap,"OPERATOR",key=k,key_id="looks-operator",cases=("confirmed_failure",))
            case("legacy wrapped key and self-signed formal receipt",wrap,"csv","confirmed_failure",
                 expected=("HOLD","DEMO_TRUST_ROOT_REJECTED"))
            legacy_verified=3
        return dict(total=len(tests),legacy_development_only_checks=legacy_verified,
                    allowlisted_fictional_operator_paths=sum(x["result"]=="RETRY_REVIEW" for x in tests),
                    formal_demo_paths_rejected=sum(x["reason"].startswith("DEMO_") and x["result"]=="HOLD" for x in tests),
                    performed_actions=0,rows=tests)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--legacy-demo-key",type=Path,help="optional test-only legacy key, not bundled")
    print(json.dumps(main(p.parse_args().legacy_demo_key),indent=2))
