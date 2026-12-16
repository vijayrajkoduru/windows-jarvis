"""Refresh the Rust gate's parity fixture where the Python gate changed on purpose.

Upstream regenerates clients/brain/gate/tests/fixtures/gate_cases.json with a
generator kept in its dev repo (`make parity-fixtures`), which this fork does
not have. This script does the part that matters after a Python gate fix:
for every rule case whose Python verdict changed, it writes the new verdict
into the fixture and lists the case in clients/brain/gate/tests/pending_rust.json
(with the change's PR number) so the Rust parity test knows Python is stricter
until the Rust gate is ported. A case where Python got LESS strict is never
written: the script stops and prints it, for review.

    python scripts/update_gate_fixture.py --tag '#123' [--check]

The parity test accepts only a PR reference (`#` and a number). A change
with no PR ports the rule to clients/brain/gate in the same commit instead,
so nothing is listed (as the shell rules and the agent check were).
"""

from __future__ import annotations

import argparse
import re
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

FIXTURE = ROOT / "clients/brain/gate/tests/fixtures/gate_cases.json"
PENDING = ROOT / "clients/brain/gate/tests/pending_rust.json"
RANK = {None: 0, "allow": 0, "confirm": 1, "deny": 2}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True, help="the PR that made Python stricter, as #123")
    ap.add_argument("--check", action="store_true", help="print the changes, write nothing")
    args = ap.parse_args()
    if not re.fullmatch(r"#[1-9][0-9]*", args.tag):
        ap.error("--tag must be a PR reference like '#123' (tests/parity.rs accepts nothing else)")

    import pytest

    import test_gate_parity_fixture as t

    mp = pytest.MonkeyPatch()
    raw = FIXTURE.read_text(encoding="utf-8")
    data = json.loads(raw)
    changed, laxer = [], []
    for c in data["cases"]:
        p, gh, cmd, h = c["p"], c.get("g", []), c["c"], c.get("h", [])
        t.as_brain_host(mp, p)
        v = t._gate(p, gh, "mutating").rule_check(t._command(cmd), list(h))
        got = None if v is None else [v.action, v.reason]
        if got == c["v"]:
            continue
        before = None if c["v"] is None else c["v"][0]
        after = None if got is None else got[0]
        (laxer if RANK[after] < RANK[before] else changed).append((c, got))
    mp.undo()

    for c, got in changed:
        print(f"stricter  {c['p']:8} {c['c']}  {c['v']} -> {got}")
    for c, got in laxer:
        print(f"LAXER     {c['p']:8} {c['c']}  {c['v']} -> {got}")
    if laxer:
        print("stopped: a case got less strict; review it before writing the fixture")
        return 1
    if args.check or not changed:
        return 0

    for c, got in changed:
        c["v"] = got
    # The generator writes compact JSON (no spaces); keep it byte-for-byte so
    # the diff is only the changed verdicts.
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    FIXTURE.write_text(out + ("\n" if raw.endswith("\n") else ""), encoding="utf-8", newline="\n")

    pending = json.loads(PENDING.read_text(encoding="utf-8"))
    have = {(e["p"], json.dumps(e["c"], sort_keys=True)) for e in pending["rules"]}
    for c, _ in changed:
        key = (c["p"], json.dumps(c["c"], sort_keys=True))
        if key not in have:
            pending["rules"].append({"c": c["c"], "p": c["p"], "pr": args.tag})
    PENDING.write_text(json.dumps(pending, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(changed)} case(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
