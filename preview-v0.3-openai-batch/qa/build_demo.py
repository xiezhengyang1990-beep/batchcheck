"""Reproducible private demo builder; this file is not included in the .pyz."""
import ast
import hashlib
from pathlib import Path
import sys
import zipfile

root = Path(__file__).resolve().parents[1]
source = root / "preview_unbound_files.py"
digest = lambda b: hashlib.sha256(b).hexdigest()
src = source.read_text(encoding="utf-8")
lines = src.splitlines(keepends=True)
module = ast.parse(src)
funcs = {n.name:n for n in module.body if isinstance(n, ast.FunctionDef)}
def original_span(first, last):
    return "".join(lines[first-1:last])
def name(node):
    if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        return node.name
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0],ast.Name):
        return node.targets[0].id
def split_body(function, match, new_signature):
    statements = funcs[function].body
    positions = [i for i,s in enumerate(statements) if match(s)]
    assert len(positions) == 1, (function, positions)
    block = original_span(statements[positions[0]].lineno, statements[-1].end_lineno)
    built = f"{new_signature}:\n{block}"
    # The decision/body AST is the exact suffix of the validated source. No rules are implemented in this builder.
    assert [ast.dump(n) for n in ast.parse(built).body[0].body] == [ast.dump(n) for n in statements[positions[0]:]]
    return built
def assigned(target):
    return lambda s: isinstance(s, ast.Assign) and any(isinstance(t,ast.Name) and t.id == target for t in s.targets)
allowed = {
    "CLI_RESULT_NAMES", "MAX_BYTES", "MAX_ROWS", "COUNT_FIELDS", "TERMINAL_REPORTED_STATES",
    "IN_PROGRESS_REPORTED_STATES", "Unreadable", "unique", "nonfinite", "finite", "shape", "SIGNAL_BUCKETS",
    "has_text", "structured_nested_error", "response_signal", "BadMetadata", "usable_reference",
    "METADATA_ERRORS", "TEXT_ROLES", "TEXT_FILE_NAMES", "TEXT_FILE_ERRORS", "TEXT_PRESENCE", "TEXT_NO_COMPARISON",
    "text_number", "text_rows", "text_next_step", "summarize_text", "report_from_lines",
    "LARGE_FILE_ERRORS", "LARGE_FILE_WARNINGS", "LARGE_END_COUNTS",
    "CHAT_SIGNAL_BUCKETS", "CHAT_FINISH", "CHAT_UNKNOWN", "CHAT_CONFLICT",
    "chat_function_shape", "chat_tool_shape", "chat_choice_signal", "chat_response_signal",
}
passive = [n for n in module.body if name(n) in allowed]
assert {name(n) for n in passive} == allowed
def demo_source(node):
    text = original_span(node.lineno, node.end_lineno)
    if name(node) not in ("report_from_lines", "summarize_text"):
        return text
    chunks = text.splitlines(keepends=True)
    keep, omitted, private = [], 0, False
    for line in chunks:
        if line.strip() == "# BEGIN live comparison only":
            assert not private
            private = True
            omitted += 1
        elif line.strip() == "# END live comparison only":
            assert private
            private = False
        elif not private:
            keep.append(line)
    assert not private and omitted == (3 if name(node) == "report_from_lines" else 1)
    return "".join(keep).replace(", *, comparison_state=None", "") if name(node) == "report_from_lines" else "".join(keep)


core = [
    '"""Pure in-memory preview logic extracted from the pinned Batch Check source. No file entry points."""\n'
    'from collections import defaultdict\nimport hashlib\nimport json\nimport math\n',
    *(demo_source(n) for n in passive),
    split_body("read_selected", lambda s: isinstance(s,ast.If) and ast.unparse(s.test) == "len(data) > MAX_BYTES",
               "def lines_from_bytes(data)"),
    split_body("load_reported_metadata", lambda s:isinstance(s,ast.Try)
               and any(assigned("batch")(n) for n in s.body), "def decode_saved_batch(blob)"),
    split_body("metadata_comparison", assigned("roles"), "def compare_saved_batch(counts, assigned, phase, reports)"),
]
core_code = "\n\n".join(core).encode()
ast.parse(core_code, feature_version=(3,11))
assert not any(isinstance(n,ast.Call) and
               ((isinstance(n.func, ast.Name) and n.func.id=='open') or
                (isinstance(n.func,ast.Attribute) and n.func.attr in {'open','write','read','read_text','read_bytes'}))
               for n in ast.walk(ast.parse(core_code)))

entry_code = b'''"""Run only the fixed synthetic fixtures embedded in this demo archive."""
import sys

if sys.version_info < (3, 11):
    raise SystemExit("This demo requires Python 3.11 or newer.")
if sys.argv[1:]:
    print("This demo accepts no arguments and reads only its bundled synthetic example.", file=sys.stderr)
    raise SystemExit(2)

from importlib.resources import files
from demo_core import (
    CLI_RESULT_NAMES, compare_saved_batch, decode_saved_batch, lines_from_bytes,
    report_from_lines, summarize_text,
)

source = files("demo_fixtures")
reports = []
for role, basenm in CLI_RESULT_NAMES:
    lines = lines_from_bytes(source.joinpath(basenm).read_bytes())
    index = {"role": role, "file_number_within_role": 1, "expected_name": basenm, "zero_bytes": not lines}
    reports.append(report_from_lines(role, index, lines, include_signals=True))
snapshot = decode_saved_batch(source.joinpath("batch_snapshot.json").read_bytes())
comparison = compare_saved_batch(*snapshot, reports)
result = {"files": reports, "batch_metadata_comparison": comparison, "response_signals_note": True}
print("Batch Check demo | bundled synthetic files only")
print("No local data was scanned. The report below shows what the CLI would say for this example.")
print()
print(summarize_text(result))
'''
readme = b'''Batch Check v0.3 technical preview demo (fixed synthetic example)

Requires Python 3.11 or newer. Run from the folder containing your download:
    python3 -I -B BatchCheck-v0.3-demo.pyz

No dependencies to install, Git checkout, account, or extraction.
Only the three included synthetic fixtures are read. The demo accepts no input paths
and does not scan local data, confirm a batch source, write results, or resubmit jobs.
The read-only CLI is separate; the demo cannot check actual batch files.
See https://github.com/xiezhengyang1990-beep/batchcheck for the project.
'''
ast.parse(entry_code, feature_version=(3,11))
license_bytes = (root / "LICENSE").read_bytes()
examples = {n:(root / "examples/unbound" / n).read_bytes()
            for n in ("output.jsonl", "error.jsonl", "batch_snapshot.json")}
members = {
    "__main__.py": entry_code, "demo_core.py": core_code,
    "LICENSE": license_bytes, "README.txt": readme, "demo_fixtures/__init__.py": b"",
    **{"demo_fixtures/"+name: data for name,data in examples.items()},
}
if len(sys.argv) != 2:
    raise SystemExit("Usage: python3 -I -B qa/build_demo.py OUTPUT.pyz")
artifact = Path(sys.argv[1])
# Standard executable-by-Python ZIP format; ZIP_STORED and pinned metadata make builds byte-identical.
with zipfile.ZipFile(artifact, "x", compression=zipfile.ZIP_STORED) as archive:
    for path in sorted(members):
        info = zipfile.ZipInfo(path, (2026,12,10,0,0,0))
        info.create_system = 3
        info.external_attr = 0o100644 << 16
        archive.writestr(info, members[path])
print(f"{artifact.name} {artifact.stat().st_size} bytes SHA-256 {digest(artifact.read_bytes())}")
