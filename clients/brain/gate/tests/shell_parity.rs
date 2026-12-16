//! The shell rules and the agent check against Python: what
//! `shell_rules.deny_reason`, `shell_rules.confirm_reason` and
//! `starts_freefall_agent` say on Python's shell-rule corpora (attacks, asked
//! commands, everyday text, adversarial fragments at the type cap) and on
//! every text and probe of the gate fixture. Regenerate with
//! `python scripts/update_shell_rules_fixture.py` after changing either side.

use std::collections::BTreeMap;
use std::path::PathBuf;

use freefall_gate::agent::starts_freefall_agent;
use freefall_gate::normalize_for_deny;
use freefall_gate::shell::{confirm_reason, deny_reason};
use serde_json::Value;

type Answers = [Option<String>; 3];

fn fixture(name: &str) -> Value {
    let p = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("tests/fixtures")
        .join(name);
    serde_json::from_str(&std::fs::read_to_string(p).unwrap()).unwrap()
}

fn rust(text: &str) -> Answers {
    let normalized = normalize_for_deny(text);
    [
        deny_reason(text, Some(&normalized)).map(str::to_string),
        confirm_reason(text, Some(&normalized)).map(str::to_string),
        starts_freefall_agent(text).map(str::to_string),
    ]
}

fn python(v: &[Value]) -> Answers {
    let s = |i: usize| v[i].as_str().map(str::to_string);
    [s(0), s(1), s(2)]
}

fn indexed(v: &Value) -> BTreeMap<usize, Answers> {
    v.as_object()
        .unwrap()
        .iter()
        .map(|(k, a)| (k.parse().unwrap(), python(a.as_array().unwrap())))
        .collect()
}

#[test]
fn shell_rules_and_the_agent_check_match_python() {
    let shell = fixture("shell_rules_cases.json");
    let gate = fixture("gate_cases.json");
    let mut differ = Vec::new();
    let mut seen = 0;
    for case in shell["corpus"].as_array().unwrap() {
        let case = case.as_array().unwrap();
        let text = case[0].as_str().unwrap();
        let want = python(&case[1..]);
        if rust(text) != want {
            differ.push(format!("{text:?}: rust {:?}, python {want:?}", rust(text)));
        }
        seen += 1;
    }
    for (list, answers) in [("texts", "gate_texts"), ("probes", "gate_probes")] {
        let answers = indexed(&shell[answers]);
        for (i, entry) in gate[list].as_array().unwrap().iter().enumerate() {
            let text = entry[0].as_str().unwrap();
            let want = answers.get(&i).cloned().unwrap_or_default();
            let got = rust(text);
            if got != want {
                differ.push(format!("{list}[{i}] {text:?}: rust {got:?}, python {want:?}"));
            }
            seen += 1;
        }
    }
    eprintln!("shell parity: {seen} texts, {} differences", differ.len());
    assert!(
        differ.is_empty(),
        "{} differences:\n{}",
        differ.len(),
        differ.iter().take(25).cloned().collect::<Vec<_>>().join("\n")
    );
}
