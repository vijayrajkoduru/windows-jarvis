"""Write the Rust gate's shell-rule parity fixture from the Python reference.

clients/brain/gate/src/shell.rs and agent.rs port safety/shell_rules.py and
gate.starts_freefall_agent. This records what Python says for each of them on:
the attack, asked and everyday corpora of tests/test_shell_rules.py (as
written and upper-cased), its adversarial fragments repeated to the
2,000-character type cap, and every text and probe of the gate fixture
(clients/brain/gate/tests/fixtures/gate_cases.json). The Rust test
tests/shell_parity.rs requires the same answers.

    python scripts/update_shell_rules_fixture.py [--check]

Run it after changing shell_rules.py or the agent check, then port the
change to clients/brain/gate in the same commit.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

GATE_FIXTURE = ROOT / "clients/brain/gate/tests/fixtures/gate_cases.json"
OUT = ROOT / "clients/brain/gate/tests/fixtures/shell_rules_cases.json"
CAP = 2000


def corpus() -> list[str]:
    import test_shell_rules as t

    out: list[str] = []
    for texts in (t.DENIED, t.ASKED, t.BENIGN):
        for text in texts:
            out += [text, text.upper()]
    out += [(unit * (CAP // len(unit) + 1))[:CAP] for unit in t.ADVERSARIAL]
    return list(dict.fromkeys(out))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="fail if the fixture is out of date, write nothing")
    args = ap.parse_args()

    from freefall.safety import shell_rules
    from freefall.safety.gate import normalize_for_deny, starts_freefall_agent

    def answers(text: str) -> list[str | None]:
        normalized = normalize_for_deny(text)
        return [
            shell_rules.deny_reason(text, normalized),
            shell_rules.confirm_reason(text, normalized),
            starts_freefall_agent(text),
        ]

    gate = json.loads(GATE_FIXTURE.read_text(encoding="utf-8"))

    def by_index(entries: list) -> dict[str, list]:
        # Each entry is [text, verdict, ...]; only texts with an answer are kept.
        out = {}
        for i, entry in enumerate(entries):
            a = answers(entry[0])
            if any(a):
                out[str(i)] = a
        return out

    doc = {
        "generated_by": "scripts/update_shell_rules_fixture.py",
        "python": platform.python_version(),
        "about": "[deny_reason, confirm_reason, starts_freefall_agent] per text; gate_texts and "
        "gate_probes index gate_cases.json's texts and probes, and leave out texts with no answer",
        "corpus": [[text, *answers(text)] for text in corpus()],
        "gate_texts": by_index(gate["texts"]),
        "gate_probes": by_index(gate["probes"]),
    }
    body = json.dumps(doc, ensure_ascii=False, separators=(",", ":")) + "\n"
    if args.check:
        current = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if current != body:
            print(f"{OUT.relative_to(ROOT)} is out of date: run scripts/update_shell_rules_fixture.py")
            return 1
        return 0
    OUT.write_text(body, encoding="utf-8", newline="\n")
    kept = len(doc["gate_texts"]) + len(doc["gate_probes"])
    print(f"{len(doc['corpus'])} corpus texts, {kept} gate texts with an answer -> {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
