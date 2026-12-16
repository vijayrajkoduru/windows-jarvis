"""The Rust gate's shell-rule fixture still says what this Python does.

clients/brain/gate/tests/fixtures/shell_rules_cases.json holds what
shell_rules.deny_reason, shell_rules.confirm_reason and
gate.starts_freefall_agent answer on the shell-rule corpora and on every text
of the gate fixture; the Rust port (clients/brain/gate/src/shell.rs and
agent.rs, tests/shell_parity.rs) must give the same answers. This test asks
the Python again, so a change to the shell rules, the agent check or their
corpora fails here until the fixture is regenerated
(`python scripts/update_shell_rules_fixture.py`) and the change is ported.
"""

from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path

from freefall.safety import shell_rules
from freefall.safety.gate import normalize_for_deny, starts_freefall_agent

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "clients/brain/gate/tests/fixtures/shell_rules_cases.json"
GATE_FIXTURE = ROOT / "clients/brain/gate/tests/fixtures/gate_cases.json"
REGENERATE = "run scripts/update_shell_rules_fixture.py and port the change to clients/brain/gate"


@lru_cache(maxsize=1)
def fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _answers(text: str) -> list[str | None]:
    normalized = normalize_for_deny(text)
    return [
        shell_rules.deny_reason(text, normalized),
        shell_rules.confirm_reason(text, normalized),
        starts_freefall_agent(text),
    ]


def test_the_corpus_is_the_current_one():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import update_shell_rules_fixture as gen
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    texts = [entry[0] for entry in fixture()["corpus"]]
    assert texts == gen.corpus(), f"test_shell_rules.py's corpora changed; {REGENERATE}"


def test_every_corpus_text_gets_the_same_answers():
    bad = [(e[0][:80], e[1:], got) for e in fixture()["corpus"] if (got := _answers(e[0])) != e[1:]]
    assert not bad, f"{len(bad)} texts changed; {REGENERATE}: {bad[:5]}"
    assert sum(1 for e in fixture()["corpus"] if e[1]) > 50, "the attack corpus is missing"


def test_every_gate_text_gets_the_same_answers():
    gate = json.loads(GATE_FIXTURE.read_text(encoding="utf-8"))
    f = fixture()
    bad = []
    for key, entries in (("gate_texts", gate["texts"]), ("gate_probes", gate["probes"])):
        kept = f[key]
        for i, entry in enumerate(entries):
            got = _answers(entry[0])
            want = kept.get(str(i), [None, None, None])
            if got != want:
                bad.append((key, i, entry[0][:80], want, got))
    assert not bad, f"{len(bad)} gate texts changed; {REGENERATE}: {bad[:5]}"
