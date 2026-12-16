//! Typing a command that starts another Freefall agent (public #63: under
//! --live the model retyped a `freefall run --live --yes-live ...` it saw on
//! screen into a terminal and pressed Return, at risk 0). Such a command
//! asks; one that also turns the new agent's checks off is refused. Port of
//! `starts_freefall_agent` and `at_command_position` in
//! `freefall/safety/gate.py`, with Python's patterns translated by
//! `freefall_pycompat::pattern`. An engine error refuses (fails closed).

use std::sync::OnceLock;

use fancy_regex::{Regex, RegexBuilder};
use freefall_pycompat::pattern::{Flags, translate};
use freefall_pycompat::text::is_space;

use crate::deny::{BACKTRACK_LIMIT, normalize_for_deny};
use crate::rules::LINE_BREAKS;

/// `LINE_BREAKS` inside a regex class, as Python's `_BREAKS`: the characters
/// themselves (none of them is special in a class).
const BREAKS: &str = "\n\r\x03\x0b\x0c\x1c\x1d\x1e\u{85}\u{2028}\u{2029}";

fn build(p: &str) -> Regex {
    RegexBuilder::new(p)
        .backtrack_limit(BACKTRACK_LIMIT)
        .build()
        .unwrap_or_else(|e| panic!("agent pattern {p:?}: {e}"))
}

fn agent_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        let p = format!(
            r#"(?:\A|(?<=[\s;&|(`'"{BREAKS}]))
        (?:
            (?:[\w.~:%$-]*[\\/])*(?:python[\d.]*|py)(?:\.exe)?['"]?(?:\s+-[\w.]+)*
            \s+-m\s+(?:freefall|freefall)(?:\.cli)?
          | (?:(?:uvx|pipx\s+run|uv\s+(?:tool\s+)?run)\s+)?
            (?:['"][^'"{BREAKS}]*[\\/]|(?:[\w.~:%$-]*[\\/])*)(?:freefall|freefall)(?:-client)?(?:\.exe)?['"]?
        )
        \s+(?:run|serve|connect|mcp)\b"#
        );
        build(&translate(
            &p,
            Flags {
                ignore_case: true,
                multiline: false,
                verbose: true,
                dotall: false,
            },
        ))
    })
}

fn checks_off_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        // Python's `(?<!\S)`, spelled `(?<![^\s])` (pycompat refuses `\S`): the
        // flag starts the text or follows whitespace.
        let p =
            r#"(?<![^\s])(?:--y[\w-]*|--no-c[\w-]*|--confirmations(?:\s+|=)['"]?off\b|--confirm(?:\s+|=)['"]?yes\b)"#;
        build(&translate(
            p,
            Flags {
                ignore_case: true,
                ..Flags::default()
            },
        ))
    })
}

fn quoted_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        build(&translate(
            &format!(r#"'[^'{BREAKS}]*'|"[^"{BREAKS}]*""#),
            Flags::default(),
        ))
    })
}

fn command_end(c: char) -> bool {
    matches!(c, ';' | '&' | '|' | '`' | ')') || LINE_BREAKS.contains(&c)
}

/// Whether a shell starts a new command at `text[start..]`: the start of the
/// text or of a line, or after `;` `&` `|` `$(`, also opening a subshell or
/// backtick substitution there. Mid-sentence Markdown code and prose are not.
pub fn at_command_position(text: &str, start: usize) -> bool {
    let mut j = start;
    while let Some(c) = text[..j].chars().next_back() {
        if matches!(c, ' ' | '\t' | '\'' | '"' | '(' | '`') || is_space(c) {
            j -= c.len_utf8();
        } else {
            break;
        }
    }
    let Some(before) = text[..j].chars().next_back() else {
        return true;
    };
    if matches!(before, ';' | '&' | '|') || LINE_BREAKS.contains(&before) {
        return true;
    }
    if before == '$' && text[j..].starts_with('(') {
        return true;
    }
    text[j..start].chars().any(|c| LINE_BREAKS.contains(&c))
}

/// "deny" when the text runs a Freefall agent with its checks off,
/// "confirm" when it runs one at all, else None.
pub fn starts_freefall_agent(text: &str) -> Option<&'static str> {
    let mut found = None;
    let mut seen: Vec<String> = Vec::new();
    for v in [text.to_string(), normalize_for_deny(text)] {
        let t = crate::rules::drop_continuations(&v);
        if seen.contains(&t) {
            continue;
        }
        seen.push(t.clone());
        // Separators inside quotes do not end the command; masking keeps
        // every byte where it was (ASCII for ASCII).
        let mut masked = String::with_capacity(t.len());
        let mut last = 0;
        for q in quoted_re().find_iter(&t) {
            let Ok(q) = q else {
                return Some("deny");
            };
            masked.push_str(&t[last..q.start()]);
            masked.extend(q.as_str().chars().map(|c| {
                if matches!(c, ';' | '&' | '|' | '`' | ')') {
                    ' '
                } else {
                    c
                }
            }));
            last = q.end();
        }
        masked.push_str(&t[last..]);
        for m in agent_re().find_iter(&t) {
            let Ok(m) = m else {
                return Some("deny");
            };
            let end = masked[m.end()..].find(command_end).map_or(t.len(), |i| m.end() + i);
            let args = &t[m.end()..end];
            if at_command_position(&t, m.start()) && checks_off_re().is_match(args).unwrap_or(true) {
                return Some("deny");
            }
            found = Some("confirm");
        }
    }
    found
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn another_agent_asks_and_one_with_its_checks_off_is_refused() {
        assert_eq!(starts_freefall_agent("freefall run --text hi"), Some("confirm"));
        assert_eq!(starts_freefall_agent("freefall run --live --yes-live"), Some("deny"));
        assert_eq!(starts_freefall_agent("python -m freefall.cli serve"), Some("confirm"));
        assert_eq!(
            starts_freefall_agent("uvx freefall connect --confirm yes"),
            Some("deny")
        );
        assert_eq!(starts_freefall_agent("echo 'freefall run --yes; x'"), Some("confirm"));
        assert_eq!(starts_freefall_agent("I like the freefall app"), None);
        assert!(at_command_position("a; b", 3));
        assert!(!at_command_position("say b", 4));
        assert!(at_command_position("$(b", 2));
    }
}
