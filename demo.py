"""Print a synthetic demonstration. Its example judgments are not operator output."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import batchcheck as gate
from synthetic_fixtures import BATCH, SEAL, write

CASES=("recovered_complete","recovered_tail_truncated","explicit_zero",
       "mixed_source_same_id_and_ref","confirmed_failure")
SOURCES={"csv":"column-sim","jsonl":"grouped-sim"}


def view(fmt):
    with TemporaryDirectory(prefix="batch-demo-ephemeral-") as t:
        root=Path(t)
        key=write(root,"DEMO",cases=CASES,formats=(fmt,))
        rows=[]
        for case in CASES:
            f=root/fmt/case
            _,result=gate.public_report(SimpleNamespace(format=fmt,batch=BATCH,source=SOURCES[fmt],seal=SEAL,
                      manifest=f/f"request.{fmt}",attempts=f/f"attempts.{fmt}",receipt=[f/"receipt.json"],
                      trust_root=key),"DEMO")
            # Keep demo output deliberately incompatible with the operator report.
            if "items" in result:
                subject=result["items"][0]
            else:
                subject=result
            rows.append({"sample":case,"demo_outcome":subject["status"],"reason":subject["reason"]})
        return dict(mode="DEMO/SYNTHETIC",format=fmt,fictional_cases=rows,
                    production_usable=False,performed_actions=0,retry_review_items=[])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--format",choices=SOURCES,required=True)
    args=p.parse_args()
    print(json.dumps(view(args.format),indent=2))


if __name__=="__main__": main()
