//! What the Windows app decides, on any OS: its settings file, the providers
//! it offers, which keys go to the brain, the mode a session really gets,
//! and what it tells the user about where the screen and voice go. Ported
//! from the macOS app (BrainLaunch.swift, Disclosure.swift) so both say the
//! same thing.

use std::path::{Path, PathBuf};

use freefall_client_core::protocol::Mode;
use serde::{Deserialize, Serialize};

pub const DEFAULT_BRAIN_URL: &str = "ws://127.0.0.1:8765/v1/session";

/// A provider the app offers.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Provider {
    pub name: &'static str,
    /// The brain's spec prefix.
    pub vendor: &'static str,
    /// Credential Manager entry = the brain's variable; None: no key.
    pub key_env: Option<&'static str>,
    pub default_model: &'static str,
    /// Where to get a key, in plain words.
    pub key_hint: &'static str,
}

impl Provider {
    /// Replays a fixed script without looking at the screen: dry run only.
    pub fn scripted(&self) -> bool {
        self.vendor == "fake"
    }

    pub fn spec(&self, model: Option<&str>) -> String {
        let model = model
            .map(str::trim)
            .filter(|m| !m.is_empty())
            .unwrap_or(self.default_model);
        format!("{}:{model}", self.vendor)
    }
}

pub const PROVIDERS: &[Provider] = &[
    Provider {
        name: "OpenRouter",
        vendor: "openrouter",
        key_env: Some("OPENROUTER_API_KEY"),
        default_model: "google/gemini-3.1-flash-lite",
        key_hint: "One key for many models: openrouter.ai/keys",
    },
    Provider {
        name: "OpenAI",
        vendor: "openai",
        key_env: Some("OPENAI_API_KEY"),
        default_model: "gpt-6-luna",
        key_hint: "platform.openai.com/api-keys",
    },
    Provider {
        name: "Anthropic",
        vendor: "anthropic",
        key_env: Some("ANTHROPIC_API_KEY"),
        default_model: "claude-haiku-5-5",
        key_hint: "console.anthropic.com/settings/keys",
    },
    Provider {
        name: "Gemini",
        vendor: "gemini",
        key_env: Some("GEMINI_API_KEY"),
        default_model: "gemini-3.1-flash-lite",
        key_hint: "aistudio.google.com/apikey",
    },
    Provider {
        name: "DeepSeek",
        vendor: "deepseek",
        key_env: Some("DEEPSEEK_API_KEY"),
        default_model: "deepseek-flash",
        key_hint: "platform.deepseek.com/api_keys",
    },
    Provider {
        name: "Local",
        vendor: "ollama",
        key_env: None,
        default_model: "qwen2.5vl:7b",
        key_hint: "Runs on this PC with Ollama, no key needed",
    },
    Provider {
        name: "Demo",
        vendor: "fake",
        key_env: None,
        default_model: "demo",
        key_hint: "A scripted model for a first look: no key, no network",
    },
];

/// The provider of a spec ("openai:gpt-6-luna"); an unknown vendor is
/// treated as needing no key the app knows of.
pub fn provider_of(spec: &str) -> Option<&'static Provider> {
    let vendor = spec.split(':').next().unwrap_or("").trim().to_ascii_lowercase();
    PROVIDERS.iter().find(|p| p.vendor == vendor)
}

/// The keys handed to the brain the app starts: the provider's, and
/// OpenAI's, which the brain uses for speech-to-text and the safety check.
/// Other stored keys stay in Credential Manager.
pub fn brain_key_envs(provider: &str) -> Vec<&'static str> {
    let mut out = Vec::new();
    if let Some(k) = provider_of(provider).and_then(|p| p.key_env) {
        out.push(k);
    }
    if !out.contains(&"OPENAI_API_KEY") {
        out.push("OPENAI_API_KEY");
    }
    out
}

/// The mode a session really gets: the Demo model is a dry run (its script
/// would click and type blindly) or Guide (which never acts), and Drive
/// needs the user's consent.
pub fn effective_mode(requested: Mode, provider: &str, drive_consent: bool) -> Mode {
    if provider_of(provider).is_some_and(|p| p.scripted()) {
        return if requested == Mode::Guide {
            Mode::Guide
        } else {
            Mode::DryRun
        };
    }
    if requested == Mode::Drive && !drive_consent {
        return Mode::Background;
    }
    requested
}

/// The app's settings: %APPDATA%\Freefall\settings.json. Keys are never here
/// (Credential Manager), nor anything the brain's own config decides.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(default)]
pub struct Settings {
    /// Setup finished.
    pub onboarded: bool,
    /// Companies named in the disclosure the user accepted; None before
    /// the first acceptance.
    pub shared_with: Option<Vec<String>>,
    /// "vendor:model".
    pub provider: String,
    pub mode: Mode,
    /// The user allowed drive mode (it moves the real mouse and keyboard).
    pub drive_consent: bool,
    pub stt: Option<String>,
    pub stt_language: Option<String>,
    pub speak_replies: bool,
    /// How long a risky step waits for the user's yes; no answer is no.
    pub confirm_seconds: u32,
    pub brain_url: String,
    /// Start the brain when nothing listens at `brain_url`.
    pub start_brain: bool,
    /// Private mode: only this app's windows (its executable name).
    pub private_app: Option<String>,
    /// Hold Ctrl+Space to talk. Off, Ctrl+Space stays the other apps' own
    /// and talking is by the wake word ("Jarvis", clients/windows/jarvis);
    /// takes effect the next time the app starts.
    pub push_to_talk: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            onboarded: false,
            shared_with: None,
            provider: PROVIDERS[0].spec(None),
            mode: Mode::DryRun,
            drive_consent: false,
            stt: None,
            stt_language: None,
            speak_replies: false,
            confirm_seconds: 10,
            brain_url: DEFAULT_BRAIN_URL.into(),
            start_brain: true,
            private_app: None,
            push_to_talk: true,
        }
    }
}

pub const CONFIRM_SECONDS: std::ops::RangeInclusive<u32> = 1..=30;

impl Settings {
    /// From the file's text; anything unreadable is the default, and values
    /// out of range are brought back in.
    pub fn parse(text: &str) -> Settings {
        let mut s: Settings = serde_json::from_str(text).unwrap_or_default();
        s.confirm_seconds = s
            .confirm_seconds
            .clamp(*CONFIRM_SECONDS.start(), *CONFIRM_SECONDS.end());
        if s.brain_url.trim().is_empty() {
            s.brain_url = DEFAULT_BRAIN_URL.into();
        }
        if s.provider.trim().is_empty() {
            s.provider = PROVIDERS[0].spec(None);
        }
        s
    }

    pub fn load(path: &Path) -> Settings {
        std::fs::read_to_string(path)
            .map(|t| Settings::parse(&t))
            .unwrap_or_default()
    }

    /// Written whole to a new file, then moved over the old one.
    pub fn save(&self, path: &Path) -> Result<(), String> {
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("could not create {}: {e}", dir.display()))?;
        }
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        let tmp = path.with_extension("json.tmp");
        std::fs::write(&tmp, text).map_err(|e| format!("could not write {}: {e}", tmp.display()))?;
        std::fs::rename(&tmp, path).map_err(|e| format!("could not save {}: {e}", path.display()))
    }

    pub fn mode(&self) -> Mode {
        effective_mode(self.mode, &self.provider, self.drive_consent)
    }

    /// The brain's port, from a loopback `ws://127.0.0.1:PORT/...` URL.
    pub fn brain_port(&self) -> Option<u16> {
        freefall_client_core::transport::loopback_addr(&self.brain_url)
            .ok()
            .map(|a| a.port())
    }

    /// Who receives the screen and voice with these settings.
    pub fn recipients(&self, openai_key: bool) -> Vec<String> {
        recipients(&self.provider, openai_key)
    }

    /// The user accepted a disclosure that names everyone in `recipients`.
    pub fn consent_covers(&self, recipients: &[String]) -> bool {
        self.shared_with
            .as_ref()
            .is_some_and(|ok| recipients.iter().all(|r| ok.contains(r)))
    }

    /// "I understand": the accepted companies grow to include these.
    pub fn accept(&mut self, recipients: &[String]) {
        let ok = self.shared_with.get_or_insert_with(Vec::new);
        for r in recipients {
            if !ok.contains(r) {
                ok.push(r.clone());
            }
        }
        ok.sort();
    }
}

/// %APPDATA%\Freefall (settings) and %LOCALAPPDATA%\Freefall\Logs (the brain's log).
pub fn settings_path(appdata: &Path) -> PathBuf {
    appdata.join("Freefall").join("settings.json")
}

pub fn brain_log_path(local_appdata: &Path) -> PathBuf {
    local_appdata.join("Freefall").join("Logs").join("brain.log")
}

/// Where verified update installers are kept until they run.
pub fn updates_dir(local_appdata: &Path) -> PathBuf {
    local_appdata.join("Freefall").join("Updates")
}

/// The company that receives data for a vendor prefix; None when nothing
/// leaves the PC (a local model, the scripted Demo).
pub fn company(vendor: &str) -> Option<&'static str> {
    Some(match vendor.to_ascii_lowercase().as_str() {
        "openrouter" => "OpenRouter",
        "openai" | "openai-realtime" | "realtime" | "chatgpt" | "codex" => "OpenAI",
        "anthropic" => "Anthropic",
        "gemini" | "gemini-live" | "gemini-computer-use" => "Google",
        "deepseek" => "DeepSeek",
        "dashscope" | "qwen" | "qwen-omni" => "Alibaba Cloud",
        _ => return None,
    })
}

/// The company behind a routed model id (`google/gemini-3.1-flash-lite`).
pub fn model_company(model: &str) -> Option<&'static str> {
    let (prefix, _) = model.split_once('/')?;
    Some(match prefix.to_ascii_lowercase().as_str() {
        "google" => "Google",
        "openai" => "OpenAI",
        "anthropic" => "Anthropic",
        "meta-llama" | "meta" => "Meta",
        "mistralai" | "mistral" => "Mistral",
        "qwen" => "Alibaba Cloud",
        "x-ai" | "xai" => "xAI",
        "deepseek" => "DeepSeek",
        "moonshotai" => "Moonshot AI",
        "z-ai" => "Zhipu AI",
        "amazon" => "Amazon",
        "microsoft" => "Microsoft",
        "cohere" => "Cohere",
        _ => return None,
    })
}

/// "OpenAI", or for a router that passes the request on, "OpenRouter (Google model)".
pub fn planner_name(provider: &str) -> Option<String> {
    let (vendor, model) = provider.split_once(':').unwrap_or((provider, ""));
    let c = company(vendor)?;
    match model_company(model) {
        Some(routed) if routed != c => Some(format!("{c} ({routed} model)")),
        _ => Some(c.to_string()),
    }
}

/// Who receives data while Freefall runs: the planner's company, and OpenAI
/// when its key is stored (speech-to-text and the safety check).
pub fn recipients(provider: &str, openai_key: bool) -> Vec<String> {
    let mut out = Vec::new();
    if let Some(p) = planner_name(provider) {
        out.push(p);
    }
    if openai_key && !out.iter().any(|r| r == "OpenAI") {
        out.push("OpenAI".into());
    }
    out
}

/// "OpenAI", "OpenAI and Google", "OpenRouter, Google and OpenAI".
pub fn list(names: &[String]) -> String {
    match names {
        [] => String::new(),
        [one] => one.clone(),
        [rest @ .., last] => format!("{} and {last}", rest.join(", ")),
    }
}

/// The setup screen's disclosure, shown before any frame is sent.
pub fn first_run(recipients: &[String]) -> String {
    if recipients.is_empty() {
        return "JARVIS reads your screen, your voice and the text of the app you are using on this PC only, \
                while it is running."
            .into();
    }
    format!(
        "JARVIS sends your screen, your voice and the text of the app you are using to {}, while it is running.",
        list(recipients)
    )
}

/// How to talk: hold the talk keys, or say the wake word.
pub fn talk_hint(push_to_talk: bool) -> &'static str {
    if push_to_talk {
        "Hold Ctrl+Space to talk"
    } else {
        "Say \"Jarvis\" to talk"
    }
}

/// [`talk_hint`] inside a sentence: "hold Ctrl+Space to talk".
pub fn talk_hint_in_sentence(push_to_talk: bool) -> String {
    let hint = talk_hint(push_to_talk);
    hint[..1].to_lowercase() + &hint[1..]
}

/// The tray tooltip: what is sent, and how to talk.
pub fn tray_tip(recipients: &[String], connected: bool, push_to_talk: bool) -> String {
    let hint = talk_hint(push_to_talk);
    if !connected {
        return format!("JARVIS: {}. Not sending anything.", talk_hint_in_sentence(push_to_talk));
    }
    let what = if recipients.is_empty() {
        "Stays on this PC".to_string()
    } else {
        format!("Shared with {} when you ask", list(recipients))
    };
    // Shell_NotifyIcon keeps at most 127 characters.
    let tip = format!("JARVIS: {what}. {hint}.");
    tip.chars().take(127).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn providers_match_the_brains_key_names() {
        for p in PROVIDERS {
            if let Some(k) = p.key_env {
                assert!(crate::secrets::check_env_name(k).is_ok(), "{k}");
                assert_eq!(crate::secrets::for_vendor(p.vendor).unwrap().env, k);
            }
        }
        assert_eq!(PROVIDERS[1].spec(None), "openai:gpt-6-luna");
        assert_eq!(PROVIDERS[1].spec(Some(" gpt-x ")), "openai:gpt-x");
        assert_eq!(provider_of("Anthropic:claude").unwrap().name, "Anthropic");
        assert_eq!(provider_of("nope:1"), None);
    }

    #[test]
    fn the_brain_gets_the_providers_key_and_openais_only() {
        assert_eq!(brain_key_envs("anthropic:x"), ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"]);
        assert_eq!(brain_key_envs("openai:x"), ["OPENAI_API_KEY"]);
        assert_eq!(brain_key_envs("fake:demo"), ["OPENAI_API_KEY"]);
    }

    #[test]
    fn demo_never_acts_and_drive_needs_consent() {
        assert_eq!(effective_mode(Mode::Drive, "fake:demo", true), Mode::DryRun);
        assert_eq!(effective_mode(Mode::Guide, "fake:demo", true), Mode::Guide);
        assert_eq!(effective_mode(Mode::Drive, "openai:x", false), Mode::Background);
        assert_eq!(effective_mode(Mode::Drive, "openai:x", true), Mode::Drive);
        assert_eq!(effective_mode(Mode::Background, "openai:x", false), Mode::Background);
    }

    #[test]
    fn settings_survive_a_round_trip_and_bad_files() {
        let dir = std::env::temp_dir().join(format!("freefall-settings-{}", std::process::id()));
        let path = settings_path(&dir);
        assert_eq!(Settings::load(&path), Settings::default(), "no file: defaults");
        let mut s = Settings {
            onboarded: true,
            mode: Mode::Drive,
            drive_consent: true,
            ..Settings::default()
        };
        s.accept(&["OpenAI".into()]);
        s.save(&path).unwrap();
        assert_eq!(Settings::load(&path), s);
        assert!(!std::fs::read_to_string(&path).unwrap().contains("API_KEY"));
        std::fs::write(&path, "{not json").unwrap();
        assert_eq!(Settings::load(&path), Settings::default());
        assert_eq!(Settings::parse(r#"{"confirm_seconds": 999}"#).confirm_seconds, 30);
        assert_eq!(
            Settings::parse(r#"{"confirm_seconds": 0, "brain_url": " "}"#).confirm_seconds,
            1
        );
        assert_eq!(Settings::parse(r#"{"brain_url": ""}"#).brain_url, DEFAULT_BRAIN_URL);
        assert_eq!(Settings::parse(r#"{"mode": "guide"}"#).mode, Mode::Guide);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn only_loopback_brains_have_a_port() {
        let mut s = Settings::default();
        assert_eq!(s.brain_port(), Some(8765));
        s.brain_url = "ws://example.com:8765/v1/session".into();
        assert_eq!(s.brain_port(), None);
    }

    #[test]
    fn consent_names_everyone_who_receives_data() {
        assert_eq!(
            recipients("openrouter:google/gemini-3.1-flash-lite", true),
            ["OpenRouter (Google model)", "OpenAI"]
        );
        assert_eq!(recipients("openai:gpt-6-luna", true), ["OpenAI"]);
        assert_eq!(recipients("ollama:qwen", false), Vec::<String>::new());
        assert_eq!(recipients("fake:demo", true), ["OpenAI"]);
        let mut s = Settings::default();
        let r = recipients("anthropic:x", true);
        assert!(!s.consent_covers(&r), "nothing accepted yet");
        assert!(!s.consent_covers(&[]), "even an empty list needs the first acceptance");
        s.accept(&r);
        assert!(s.consent_covers(&r));
        assert!(
            !s.consent_covers(&recipients("gemini:x", true)),
            "a new company asks again"
        );
    }

    #[test]
    fn the_disclosure_reads_as_a_sentence() {
        assert_eq!(list(&["A".into(), "B".into(), "C".into()]), "A, B and C");
        assert_eq!(
            first_run(&["OpenAI".into()]),
            "JARVIS sends your screen, your voice and the text of the app you are using to OpenAI, while it is running."
        );
        assert!(first_run(&[]).contains("on this PC only"));
        assert_eq!(
            tray_tip(&["OpenAI".into()], true, true),
            "JARVIS: Shared with OpenAI when you ask. Hold Ctrl+Space to talk."
        );
        assert_eq!(
            tray_tip(&[], true, false),
            "JARVIS: Stays on this PC. Say \"Jarvis\" to talk."
        );
        assert!(tray_tip(&[], false, true).contains("Not sending anything"));
        let many: Vec<String> = (0..40).map(|i| format!("Company {i}")).collect();
        assert!(tray_tip(&many, true, true).chars().count() <= 127);
    }
}
