"""Run the static synthetic case from any working directory, without signing anything."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parent
EXAMPLE=ROOT/"examples"/"quickstart"


def invoke(program,args):
    result=subprocess.run([sys.executable,"-B",str(ROOT/program),*args],
                          capture_output=True,text=True,check=False,timeout=8)
    if result.returncode not in (0,2):
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--format",choices=("csv","jsonl"),default="csv")
    args=parser.parse_args()
    base=["--format",args.format,"--batch","fiction-batch-002","--source","fiction-source",
          "--manifest",str(EXAMPLE/f"requests.{args.format}"),"--attempts",str(EXAMPLE/f"attempts.{args.format}")]
    pre=invoke("preflight.py",base+["--request-map",str(EXAMPLE/"request-map.csv"),
                                    "--requested-urls",str(EXAMPLE/"original-urls.csv")])
    formal=invoke("batchcheck.py",base+["--seal","fiction-seal"])
    print("Quickstart / SYNTHETIC; no trust root, signing, receipt or retry")
    print(f"Preflight: {pre['status']} ({', '.join(x['code'] for x in pre['observations']['findings'])})")
    print(f"Visible success for review: {', '.join(x['item_id'] for x in formal['observations']['visible_successful_attempts'])}")
    print(f"Independent receipt gate: {formal['receipt_gate']['status']} ({formal['receipt_gate']['reason']})")
    print(f"Manual retry-review list: {formal['retry_review_items']}")


if __name__=="__main__": main()
