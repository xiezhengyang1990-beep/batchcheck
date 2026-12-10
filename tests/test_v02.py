"""Run v0.2 CLI matrix from a fresh directory. Uses only synthetic tests."""
import copy,csv,hashlib,json
from pathlib import Path
import shutil,subprocess,sys
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from synthetic_fixtures import BATCH,SEAL,issue,serialize,write
DEMO=ROOT/"examples"/"quickstart"
SOURCES={"csv":"column-sim","jsonl":"grouped-sim"}


def run(name,*args,cwd,code):
    r=subprocess.run([sys.executable,"-B",str(ROOT/name),*map(str,args)],
                     cwd=cwd,capture_output=True,text=True,timeout=10)
    assert r.returncode==code,(name,r.returncode,r.stdout,r.stderr)
    return r.stdout


def rows(p):
    if p.suffix==".csv":
        with p.open(newline="") as f:
            obj=csv.DictReader(f)
            return obj.fieldnames,list(obj)
    return None,[json.loads(l) for l in p.read_text().splitlines() if l.strip()]


def save(p,header,data):
    if header:
        with p.open("w",newline="") as f:
            w=csv.DictWriter(f,header,lineterminator="\n");w.writeheader();w.writerows(data)
    else:
        p.write_bytes(b"".join(map(serialize,data)))


def flags(fmt,folder,batch="fiction-batch-002",source="fiction-source",stem="requests"):
    return ["--format",fmt,"--batch",batch,"--source",source,"--manifest",folder/f"{stem}.{fmt}",
            "--attempts",folder/f"attempts.{fmt}"]


def terminal(fmt,case,root):
    f=root/fmt/case
    b=flags(fmt,f,BATCH,SOURCES[fmt],"request")
    proof=["--seal",SEAL,"--trust-root",root/"trust.json","--receipt",f/"receipt.json"]
    return f,b,proof


def safe(out):
    assert out["performed_actions"]==0 and not out["retry_review_items"]
    assert out["report_version"]=="0.2"


def findings(out):
    return {r["code"]:r for r in out["observations"]["findings"]}


def assert_unsigned(raw, expect):
    v=json.loads(raw); safe(v)
    assert v["schema"]==3 and not v["receipt_verified"] and v["receipt_gate"]["status"]=="HOLD"
    assert not v["receipt_gate"]["execution_authorized"] and not v["observations"]["action_authority"]
    assert set(x["item_id"] for x in v["observations"]["visible_successful_attempts"])==expect
    return v


def main():
    cases=[]
    with TemporaryDirectory(prefix="batchcheck-v02-qa-") as w:
        w=Path(w);cwd=w/"fresh";cwd.mkdir()
        op=w/"operator"
        write(op,"OPERATOR",cases=("recovered_complete","confirmed_failure","explicit_zero"))
        for fmt in ("csv","jsonl"):
            def passed(label):cases.append(fmt+": "+label)
            q=run("quickstart.py","--format",fmt,cwd=cwd,code=0)
            assert "Visible success for review: amber" in q and "MISSING_ATTEMPT" in q and "Manual retry-review list: []" in q
            assert not list(cwd.iterdir())
            passed("unsigned quickstart from empty directory")
            mixed=w/f"{fmt}-mixed";shutil.copytree(DEMO,mixed)
            att=mixed/f"attempts.{fmt}"
            h,orig=rows(att)
            b=flags(fmt,mixed)
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),{"amber"})
            assert oo["reason"]=="RECEIPT_REQUIRED" and "MISSING_ATTEMPT" in findings(oo)
            passed("unsigned valid success with an unrelated missing attempt")
            pp=json.loads(run("preflight.py",*b,"--request-map",mixed/"request-map.csv",
                             "--requested-urls",mixed/"original-urls.csv",cwd=cwd,code=2));safe(pp)
            assert pp["mapping_scope"]=="EXACT_ORIGINAL_URL_COMPARISON" and "MISSING_ATTEMPT" in findings(pp)
            passed("exact private URL map with missing raw evidence")
            urls=mixed/"original-urls.csv"
            urls.write_text(urls.read_text().replace("?source=sample","?source=other"))
            oo=json.loads(run("preflight.py",*b,"--request-map",mixed/"request-map.csv",
                              "--requested-urls",urls,cwd=cwd,code=2))
            assert "EXACT_URL_MISMATCH" in findings(oo)
            passed("query variants are not silently normalized")
            # The URL sidecar can disagree even when the normalized receipt-free
            # observation itself contains sound-looking identity and success fields.
            url_work=w/f"{fmt}-attribution";shutil.copytree(DEMO,url_work)
            attribution_attempts=url_work/f"attempts.{fmt}"
            at_header,at_rows=rows(attribution_attempts)
            moss=copy.deepcopy(at_rows[0])
            if fmt=="csv":
                moss.update(item_id="moss",input_ref="ref-m",attempt_id="attempt-moss")
            else:
                moss["job"].update(name="moss",input_fingerprint="ref-m")
                moss["timeline"][0]["try"]["token"]="attempt-moss"
            save(attribution_attempts,at_header,at_rows+[moss])
            url_map=url_work/"request-map.csv"
            original=url_work/"original-urls.csv"
            canonical=url_map.read_text()
            originals=original.read_text()
            options=flags(fmt,url_work)+["--request-map",url_map,"--requested-urls",original]

            def preflight(code):
                return json.loads(run("preflight.py",*options,cwd=cwd,code=code))

            def retained(ro):
                assert not ro["mapping_proves_per_item_identity"]
                return {x["item_id"] for x in ro["observations"]["visible_successful_attempts"]}

            def withheld(ro):
                u=ro["observations"]["unattributed_successful_attempts"]
                assert all(x["suggested_handling"]=="VERIFY_REQUEST_SOURCE_BEFORE_RETENTION" for x in u)
                return {x["item_id"] for x in u}

            valid=preflight(0)
            assert retained(valid)=={"amber","moss"} and valid["mapping_scope"]=="EXACT_ORIGINAL_URL_COMPARISON"
            passed("matching URL list permits observed hints without claiming URL-to-ID proof")

            url_map.write_text(canonical.replace("https://fictional.example/a","https://fictional.example/incorrect"))
            wrong=preflight(2)
            assert "EXACT_URL_MISMATCH" in findings(wrong) and retained(wrong)=={"moss"} and withheld(wrong)=={"amber"}
            text=run("preflight.py",*options,"--text",cwd=cwd,code=2)
            assert "before retention: 1" in text and "worth retaining for review: 1" in text
            passed("wrong claimed original URL withdraws only the affected success in text and JSON")

            # A separate attributable error must never absorb an original URL
            # nobody can assign. A known wrong URL may explain one replaced slot,
            # but it cannot explain the second, extra original URL.
            unmatched_original=originals+"https://fictional.example/unassigned\n"
            original.write_text(unmatched_original)
            for label,other_map in (
                ("one known item ref",canonical.replace("amber,ref-a","amber,ref-incorrect")),
                ("one known mapped URL",canonical.replace("https://fictional.example/a","https://fictional.example/incorrect")),
            ):
                url_map.write_text(other_map)
                combo=preflight(2)
                assert findings(combo)["EXACT_URL_MISMATCH"]["unattributed_original_rows"]==1,combo
                assert retained(combo)==set() and withheld(combo)=={"amber","moss"},combo
                assert combo["observations"]["withheld_retention_scope"]=="all" and not combo["retry_review_items"]
                passed("unassignable original URL never masked by "+label)
            url_map.write_text(canonical.replace("https://fictional.example/a","https://fictional.example/wrong-1")+
                               "https://fictional.example/wrong-2,amber,ref-a\n")
            repeated=preflight(2)
            assert "DUPLICATE_MAPPED_ITEM" in findings(repeated) and retained(repeated)==set()
            assert withheld(repeated)=={"amber","moss"} and not repeated["retry_review_items"]
            passed("duplicate known map item can't explain extra original URL slots twice")
            original.write_text(originals)

            url_map.write_text(canonical.replace("https://fictional.example/a","invalid URL"))
            invalid=preflight(2)
            assert "SIDECAR_BAD_URL" in findings(invalid) and retained(invalid)=={"moss"} and withheld(invalid)=={"amber"}
            passed("invalid map URL withdraws the attributable success without suppressing the unaffected one")

            url_map.write_text(canonical)
            original.write_text(originals.replace("https://fictional.example/a","invalid URL"))
            unassigned=preflight(2)
            assert "SIDECAR_BAD_URL" in findings(unassigned) and retained(unassigned)==set()
            assert withheld(unassigned)=={"amber","moss"} and unassigned["observations"]["withheld_retention_scope"]=="all"
            passed("bad original URL without row identity withholds all dependent successful observations")

            original.write_text(originals)
            url_map.write_text("bad_header\n")
            unreadable=preflight(2)
            assert unreadable["reason"]=="SIDECAR_BAD_HEADER" and retained(unreadable)==set() and withheld(unreadable)=={"amber","moss"}
            passed("unusable sidecar cannot leave affirmative retention hints")

            # Exact duplicate snapshots are not extra output count.
            save(att,h,orig+orig)
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),{"amber"})
            assert len(oo["observations"]["visible_successful_attempts"])==1 and "EXACT_ATTEMPT_REPEAT" in findings(oo)
            passed("identical duplicate counts as one visible record")
            altered=copy.deepcopy(orig[0])
            if fmt=="csv": altered.update(state="failed",output_count="0")
            else: altered["timeline"][0]["result"].update(verdict="ERROR",delivered=0)
            save(att,h,orig+[altered])
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),set())
            assert "ATTEMPT_RECORD_CONFLICT" in findings(oo)
            passed("conflicting snapshots cannot earn observation retain")
            # Input repetition and unmatched references are exposed separately.
            save(att,h,orig)
            req=mixed/f"requests.{fmt}"
            rh,base_plan=rows(req); double=copy.deepcopy(base_plan)
            if fmt=="csv": double.append(copy.deepcopy(double[0]))
            else: double[0]["tasks"].append(copy.deepcopy(double[0]["tasks"][0]))
            save(req,rh,double)
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),set())
            assert "DUPLICATE_REQUEST" in findings(oo)
            passed("duplicate request is visible and withholds ambiguous observation")
            save(req,rh,base_plan)
            by_ref=copy.deepcopy(orig[0])
            if fmt=="csv": by_ref["input_ref"]="not-the-request"
            else: by_ref["job"]["input_fingerprint"]="not-the-request"
            save(att,h,[by_ref])
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),set())
            assert "INPUT_REFERENCE_MISMATCH" in findings(oo)
            passed("input identity mismatch never suggests retention")
            orphan=copy.deepcopy(orig[0])
            if fmt=="csv": orphan["item_id"]="not-requested"
            else: orphan["job"]["name"]="not-requested"
            save(att,h,orig+[orphan])
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),{"amber"})
            assert "ORPHAN_ATTEMPT" in findings(oo)
            passed("orphan flag preserves separately attributable success")
            tail=copy.deepcopy(orig[0])
            if fmt=="csv": tail["source_id"]="other-source"
            else: tail["context"]["engine"]="other-source"
            save(att,h,orig+[tail])
            oo=assert_unsigned(run("batchcheck.py",*b,"--seal","dummy-seal",cwd=cwd,code=2),set())
            assert oo["observations"]["reason"]=="BATCH_OR_SOURCE_MISMATCH"
            passed("wrong source never mixed into observations")
            bad=copy.deepcopy(orig[0])
            if fmt=="csv": bad["item_id"]="?"
            else: bad["timeline"][0]["result"]["delivered"]=""
            save(att,h,[bad])
            oo=json.loads(run("preflight.py",*b,cwd=cwd,code=2));safe(oo)
            assert oo["location"]["input"]=="attempts" and "field" in oo["location"]
            passed("preflight reports bad field and input role")
            _,op_flags,proof=terminal(fmt,"recovered_complete",op)
            pr=json.loads(run("preflight.py",*op_flags,cwd=cwd,code=0));safe(pr)
            assert pr["status"]=="READY_FOR_ATTESTATION" and not pr["receipt_verified"]
            passed("preflight clean shape still never verifies proof")
            ff,cb,proof=terminal(fmt,"confirmed_failure",op)
            aa=ff/f"attempts.{fmt}"
            hh,orig_rows=rows(aa)
            mod=copy.deepcopy(orig_rows[0])
            if fmt=="csv": mod["retry_hint"]=""
            else: mod["timeline"][0]["operator"]["disposition"]=""
            save(aa,hh,[mod])
            # Simulate the independent synthetic issuer signing a correct but
            # semantically incomplete export: authentic blank still isn't no/yes.
            rp=ff/"receipt.json"
            old=json.loads(rp.read_text()); old["payload"]["attempt_sha256"]=hashlib.sha256(aa.read_bytes()).hexdigest()
            key=bytes.fromhex(json.loads((op/"trust.json").read_text())["secret_hex"])
            rp.write_bytes(serialize(issue(old["payload"],key)))
            pr=json.loads(run("preflight.py",*cb,cwd=cwd,code=2));safe(pr)
            assert "RETRY_HINT_UNSPECIFIED" in findings(pr) and "not no" in findings(pr)["RETRY_HINT_UNSPECIFIED"]["message"]
            sealed=json.loads(run("batchcheck.py",*cb,*proof,cwd=cwd,code=0));safe(sealed)
            assert sealed["receipt_verified"] and sealed["receipt_gate"]["status"]=="VERIFIED"
            assert next(x for x in sealed["items"] if x["item_id"]=="sample")["status"]=="HOLD"
            passed("signed blank retry metadata stays HOLD, neither yes nor no")
            _,eb,ep=terminal(fmt,"explicit_zero",op)
            zero=json.loads(run("batchcheck.py",*eb,*ep,cwd=cwd,code=0));safe(zero)
            assert zero["receipt_verified"] and next(x for x in zero["items"] if x["item_id"]=="sample")["status"]=="COMPLETE_EMPTY"
            assert any(x["item_id"]=="sample" and x["declared_output_count"]==0 for x in zero["observations"]["visible_successful_attempts"])
            passed("explicit signed zero distinct from missing success")
            dd=json.loads(run("demo.py","--format",fmt,cwd=cwd,code=0))
            assert not dd["retry_review_items"] and not dd["production_usable"]
            passed("DEMO retains no production recommendation")
    return dict(passed=len(cases),cases=cases,actions_taken=0,scope="synthetic functional tests, no unfamiliar-user trial yet")


if __name__=="__main__": print(json.dumps(main(),indent=2))
