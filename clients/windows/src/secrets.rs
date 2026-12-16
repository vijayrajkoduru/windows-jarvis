//! Which API keys the app stores and hands to the brain, and the checks on
//! them. OS-neutral: the store itself is `win/credentials.rs`.
//!
//! Only these variable names are ever set on the brain, so a stored entry can
//! never become PATH, PYTHONPATH or any other variable that changes what the
//! brain runs.

/// One provider's key: `env` is the first name the brain reads for `vendor`
/// (src/freefall/config.py, DEFAULT_KEY_ENVS).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct KeyEnv {
    pub vendor: &'static str,
    pub env: &'static str,
    pub label: &'static str,
}

pub const KEY_ENVS: &[KeyEnv] = &[
    KeyEnv {
        vendor: "openai",
        env: "OPENAI_API_KEY",
        label: "OpenAI",
    },
    KeyEnv {
        vendor: "anthropic",
        env: "ANTHROPIC_API_KEY",
        label: "Anthropic",
    },
    KeyEnv {
        vendor: "gemini",
        env: "GEMINI_API_KEY",
        label: "Google Gemini",
    },
    KeyEnv {
        vendor: "openrouter",
        env: "OPENROUTER_API_KEY",
        label: "OpenRouter",
    },
    KeyEnv {
        vendor: "deepseek",
        env: "DEEPSEEK_API_KEY",
        label: "DeepSeek",
    },
    KeyEnv {
        vendor: "vercel",
        env: "AI_GATEWAY_API_KEY",
        label: "Vercel AI Gateway",
    },
    KeyEnv {
        vendor: "openai-compatible",
        env: "OPENAI_COMPATIBLE_API_KEY",
        label: "OpenAI-compatible server",
    },
    KeyEnv {
        vendor: "deepgram",
        env: "DEEPGRAM_API_KEY",
        label: "Deepgram",
    },
    KeyEnv {
        vendor: "dashscope",
        env: "DASHSCOPE_API_KEY",
        label: "DashScope",
    },
    KeyEnv {
        vendor: "typesafe",
        env: "TYPESAFE_API_KEY",
        label: "Typesafe",
    },
];

/// Credential Manager's longest secret (CRED_MAX_CREDENTIAL_BLOB_SIZE).
pub const MAX_KEY_BYTES: usize = 2560;

pub fn for_vendor(vendor: &str) -> Option<&'static KeyEnv> {
    KEY_ENVS.iter().find(|k| k.vendor == vendor)
}

/// The Credential Manager entry for a key: "Freefall:OPENAI_API_KEY".
pub fn target_name(env: &str) -> String {
    format!("Freefall:{env}")
}

pub fn check_env_name(env: &str) -> Result<(), String> {
    if KEY_ENVS.iter().any(|k| k.env == env) {
        Ok(())
    } else {
        Err(format!("{env:?} is not a key Freefall stores"))
    }
}

/// A key as pasted: surrounding spaces and line ends dropped; it must then be
/// printable ASCII with no spaces (every provider's keys are), so a pasted
/// sentence or a second line is refused rather than sent as a header.
pub fn check_value(value: &str) -> Result<&str, String> {
    let v = value.trim();
    if v.is_empty() {
        return Err("the key is empty".into());
    }
    if v.len() > MAX_KEY_BYTES {
        return Err(format!("the key is longer than {MAX_KEY_BYTES} characters"));
    }
    if !v.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("a key has no spaces, line breaks or non-ASCII characters: paste only the key".into());
    }
    Ok(v)
}

/// A key as shown on screen: its first and last four characters.
pub fn masked(value: &str) -> String {
    let v = value.trim();
    if v.len() < 12 || !v.is_ascii() {
        return "\u{2022}".repeat(8);
    }
    format!("{}\u{2026}{}", &v[..4], &v[v.len() - 4..])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_brains_key_names_are_stored() {
        assert!(check_env_name("OPENAI_API_KEY").is_ok());
        for bad in ["PATH", "PYTHONPATH", "FREEFALL_OWNER_TOKEN", "openai_api_key", ""] {
            assert!(check_env_name(bad).is_err(), "{bad}");
        }
        assert_eq!(for_vendor("anthropic").unwrap().env, "ANTHROPIC_API_KEY");
        assert_eq!(target_name("OPENAI_API_KEY"), "Freefall:OPENAI_API_KEY");
    }

    #[test]
    fn every_name_is_one_the_brain_reads_first() {
        // The brain's own table: each vendor's first variable must be ours.
        let config =
            std::fs::read_to_string(concat!(env!("CARGO_MANIFEST_DIR"), "/../../src/freefall/config.py")).unwrap();
        for k in KEY_ENVS {
            let line = format!("\"{}\": [\"{}\"", k.vendor, k.env);
            assert!(config.contains(&line), "config.py has no {line}");
        }
    }

    #[test]
    fn a_pasted_key_is_trimmed_and_anything_else_refused() {
        assert_eq!(check_value("  sk-abc123\r\n").unwrap(), "sk-abc123");
        assert!(check_value("   ").is_err());
        assert!(check_value("sk-abc 123").is_err());
        assert!(check_value("sk-abc\nsecond line").is_err());
        assert!(check_value("sk-\u{e9}").is_err());
        assert!(check_value(&"a".repeat(MAX_KEY_BYTES)).is_ok());
        assert!(check_value(&"a".repeat(MAX_KEY_BYTES + 1)).is_err());
    }

    #[test]
    fn a_key_is_shown_by_its_ends_only() {
        assert_eq!(masked("sk-proj-1234567890wxyz"), "sk-p\u{2026}wxyz");
        assert_eq!(masked("short"), "\u{2022}".repeat(8));
    }
}
