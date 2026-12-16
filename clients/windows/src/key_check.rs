//! "Check and save" in setup: one GET to the provider's API with the key,
//! as the macOS app does (KeyCheck.swift). Which request, and what its
//! answer means, decided here on any OS; `win::keycheck` sends it.

/// The request for a provider's own API.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Route {
    pub vendor: &'static str,
    pub base: &'static str,
    pub path: &'static str,
}

pub fn route(vendor: &str) -> Option<Route> {
    let (base, path) = match vendor {
        "openai" => ("https://api.openai.com/v1", "/models"),
        "anthropic" => ("https://api.anthropic.com/v1", "/models"),
        "gemini" => ("https://generativelanguage.googleapis.com/v1beta", "/models"),
        "openrouter" => ("https://openrouter.ai/api/v1", "/key"),
        "deepseek" => ("https://api.deepseek.com", "/models"),
        _ => return None,
    };
    let vendor = crate::app_model::PROVIDERS.iter().find(|p| p.vendor == vendor)?.vendor;
    Some(Route { vendor, base, path })
}

fn headers(vendor: &str, key: &str) -> Vec<(String, String)> {
    match vendor {
        "anthropic" => vec![
            ("x-api-key".into(), key.into()),
            ("anthropic-version".into(), "2023-06-01".into()),
        ],
        "gemini" => vec![("x-goog-api-key".into(), key.into())],
        _ => vec![("Authorization".into(), format!("Bearer {key}"))],
    }
}

/// Would the brain send keys to this base URL? As `check_base_url` in the
/// brain's config.py: https, or http only to this PC, no credentials in it.
pub fn brain_allows(url: &str) -> bool {
    let Some((scheme, rest)) = url.split_once("://") else {
        return false;
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or("");
    if authority.is_empty() || authority.contains('@') {
        return false;
    }
    let host = match authority.strip_prefix('[') {
        Some(v6) => v6.split(']').next().unwrap_or(""),
        None => authority.split(':').next().unwrap_or(""),
    };
    match scheme.to_ascii_lowercase().as_str() {
        "https" => !host.is_empty(),
        "http" => {
            let h = host.trim_end_matches('.').to_ascii_lowercase();
            h == "localhost" || h == "::1" || h.split('.').count() == 4 && h.starts_with("127.")
        }
        _ => false,
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Plan {
    /// GET this URL with these headers. `custom`: not the company's own API.
    Send {
        url: String,
        headers: Vec<(String, String)>,
        custom: bool,
    },
    /// A custom base URL the brain would refuse: save without sending the key.
    SaveUnchecked,
    /// No key, or a provider without one.
    Nothing,
}

/// `base_url`: the custom base URL the brain will use (FREEFALL_<VENDOR>_BASE_URL), if any.
pub fn plan(vendor: &str, key: &str, base_url: Option<&str>) -> Plan {
    let key = key.trim();
    let Some(r) = route(vendor).filter(|_| !key.is_empty()) else {
        return Plan::Nothing;
    };
    let custom = base_url.map(|u| u.trim().trim_end_matches('/')).unwrap_or("");
    let is_custom = !custom.is_empty() && custom != r.base;
    if is_custom && !brain_allows(custom) {
        return Plan::SaveUnchecked;
    }
    Plan::Send {
        url: format!("{}{}", if is_custom { custom } else { r.base }, r.path),
        headers: headers(r.vendor, key),
        custom: is_custom,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Verdict {
    Valid,
    Refused,
    /// Out of credit or rate limited: the key works, it is saved.
    Limited,
    Unreachable,
    /// A custom server gave no usable answer: saved, not verified.
    NotVerified,
}

/// The HTTP status (None: no answer at all) to a verdict.
pub fn verdict(status: Option<u16>, custom: bool) -> Verdict {
    let Some(status) = status else {
        return if custom {
            Verdict::NotVerified
        } else {
            Verdict::Unreachable
        };
    };
    match status {
        200..=299 => Verdict::Valid,
        401 | 403 => Verdict::Refused,
        402 | 429 => Verdict::Limited,
        400 if !custom => Verdict::Refused, // Gemini answers 400 API_KEY_INVALID
        _ if custom => Verdict::NotVerified,
        _ => Verdict::Unreachable,
    }
}

/// What setup says. A refused or unreachable key is not saved unless the
/// user chooses "Save without checking".
pub fn message(v: Verdict, provider: &str) -> String {
    match v {
        Verdict::Valid => format!("{provider} accepted the key. Saved."),
        Verdict::Limited => format!("{provider} knows the key but says it is out of credit or busy. Saved."),
        Verdict::Refused => format!("{provider} refused this key. Check it and paste it again."),
        Verdict::Unreachable => format!("Could not reach {provider} to check the key. Save it without checking?"),
        Verdict::NotVerified => "Your custom server did not confirm the key. Saved without checking.".into(),
    }
}

/// Saved by "Check and save" without asking again.
pub fn saves(v: Verdict) -> bool {
    matches!(v, Verdict::Valid | Verdict::Limited | Verdict::NotVerified)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_provider_is_checked_with_its_own_header() {
        let Plan::Send { url, headers, custom } = plan("anthropic", " sk-ant-1 ", None) else {
            panic!()
        };
        assert_eq!(url, "https://api.anthropic.com/v1/models");
        assert_eq!(headers[0], ("x-api-key".into(), "sk-ant-1".into()));
        assert!(!custom);
        let Plan::Send { url, headers, .. } = plan("openrouter", "k", None) else {
            panic!()
        };
        assert_eq!(url, "https://openrouter.ai/api/v1/key");
        assert_eq!(headers, [("Authorization".to_string(), "Bearer k".to_string())]);
        let Plan::Send { headers, .. } = plan("gemini", "g", None) else {
            panic!()
        };
        assert_eq!(headers, [("x-goog-api-key".to_string(), "g".to_string())]);
        assert_eq!(plan("ollama", "k", None), Plan::Nothing);
        assert_eq!(plan("openai", "  ", None), Plan::Nothing);
    }

    #[test]
    fn a_custom_base_url_gets_the_key_only_if_the_brain_would_send_it_there() {
        let Plan::Send { url, custom, .. } = plan("openai", "k", Some("https://gw.example.com/v1/")) else {
            panic!()
        };
        assert_eq!(url, "https://gw.example.com/v1/models");
        assert!(custom);
        assert!(matches!(
            plan("openai", "k", Some("http://127.0.0.1:4000/v1")),
            Plan::Send { .. }
        ));
        assert_eq!(
            plan("openai", "k", Some("http://gw.example.com/v1")),
            Plan::SaveUnchecked
        );
        assert_eq!(
            plan("openai", "k", Some("https://user:pw@gw.example.com")),
            Plan::SaveUnchecked
        );
        assert!(!brain_allows("ftp://x"));
        assert!(brain_allows("http://[::1]:8000"));
        assert!(brain_allows("http://localhost:11434/v1"));
    }

    #[test]
    fn answers_mean_what_the_mac_app_says() {
        assert_eq!(verdict(Some(200), false), Verdict::Valid);
        assert_eq!(verdict(Some(401), false), Verdict::Refused);
        assert_eq!(verdict(Some(400), false), Verdict::Refused);
        assert_eq!(verdict(Some(400), true), Verdict::NotVerified);
        assert_eq!(verdict(Some(429), false), Verdict::Limited);
        assert_eq!(verdict(Some(500), false), Verdict::Unreachable);
        assert_eq!(verdict(None, false), Verdict::Unreachable);
        assert_eq!(verdict(None, true), Verdict::NotVerified);
        assert!(saves(Verdict::Limited) && !saves(Verdict::Refused) && !saves(Verdict::Unreachable));
        assert_eq!(message(Verdict::Valid, "OpenAI"), "OpenAI accepted the key. Saved.");
    }
}
