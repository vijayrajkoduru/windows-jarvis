//! What `open "name"` opens: an app, a folder, a web address or a mail draft.
//! The rules are here, the lookup and the launch are each client's
//! ([`Opener`]). Opening posts no input events.

use crate::privacy::TargetBinding;

/// Longest web address or mail draft (the brain's MAX_LINK_CHARS).
pub const MAX_LINK_CHARS: usize = 200;
pub const NOT_FOUND: &str = "open_not_found";
const SCHEME_REFUSED: &str = "open_scheme_refused";
const INVALID_URL: &str = "open_invalid_url";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Kind {
    App,
    Folder,
    Url,
    Draft,
}

impl Kind {
    /// `observed.open` in the command's result.
    pub fn name(self) -> &'static str {
        match self {
            Kind::App => "app",
            Kind::Folder => "folder",
            Kind::Url => "url",
            Kind::Draft => "draft",
        }
    }
}

/// Something found, not opened yet.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Found {
    pub kind: Kind,
    /// The app's display name; the folder or address otherwise.
    pub name: String,
    /// What the client launches: its own app id, a folder path or an address.
    pub id: String,
}

pub trait Opener {
    /// The app or folder called `name`; it opens nothing.
    fn find(&mut self, name: &str) -> Option<Found>;
    /// Open it, or bring it forward when it is open already. `front`: the
    /// user is to see it in front (drive mode).
    fn open(&mut self, found: &Found, front: bool) -> Result<(), String>;
    /// Bring the bound app instance's window forward (Private mode, which
    /// never opens anything else).
    fn bring_forward(&mut self, target: TargetBinding) -> Result<(), String>;
}

/// `name` as a web address or mail draft; Ok(None) when it is a plain name.
/// Any other scheme (file:, javascript:, ssh:, an app's own) is refused and
/// never looked up as an app, whatever the brain sent.
pub fn link(name: &str) -> Result<Option<Found>, &'static str> {
    let text = name.trim();
    let Some((scheme, rest)) = text.split_once(':') else {
        return Ok(None);
    };
    let scheme = scheme.to_ascii_lowercase();
    let mut letters = scheme.chars();
    if !letters.next().is_some_and(|c| c.is_ascii_alphabetic())
        || !letters.all(|c| c.is_ascii_alphanumeric() || "+.-".contains(c))
    {
        return Ok(None); // "Notes: today" has a space before the colon's end
    }
    let kind = match scheme.as_str() {
        "http" | "https" => Kind::Url,
        "mailto" => Kind::Draft,
        _ => return Err(SCHEME_REFUSED),
    };
    let plain = text.chars().count() <= MAX_LINK_CHARS
        && !text
            .chars()
            .any(|c| c.is_whitespace() || "\\\"<>^`{|}".contains(c) || hidden(c))
        && decoded(text).is_some_and(|s| !s.chars().any(hidden));
    let valid = plain
        && match kind {
            Kind::Draft => draft(rest),
            _ => web(rest),
        };
    if !valid {
        return Err(INVALID_URL);
    }
    Ok(Some(Found {
        kind,
        name: text.to_string(),
        id: text.to_string(),
    }))
}

/// Control and invisible characters, which can make an address read as another.
fn hidden(c: char) -> bool {
    c.is_control()
        || matches!(c, '\u{ad}' | '\u{200b}'..='\u{200f}' | '\u{2028}'..='\u{202e}' | '\u{2060}'..='\u{206f}' | '\u{feff}')
}

/// Percent escapes resolved; None for a bad escape or bad UTF-8.
fn decoded(s: &str) -> Option<String> {
    let mut out = Vec::with_capacity(s.len());
    let mut bytes = s.bytes();
    while let Some(b) = bytes.next() {
        if b == b'%' {
            let hex = |b: Option<u8>| (b? as char).to_digit(16);
            let (hi, lo) = (hex(bytes.next())?, hex(bytes.next())?);
            out.push((hi * 16 + lo) as u8);
        } else {
            out.push(b);
        }
    }
    String::from_utf8(out).ok()
}

/// `//host[:port][/...]` without a user name or password.
fn web(rest: &str) -> bool {
    let Some(rest) = rest.strip_prefix("//") else {
        return false;
    };
    let authority = rest.split(['/', '?', '#']).next().unwrap_or_default();
    let (host, port) = match authority.split_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (authority, None),
    };
    !host.is_empty()
        && host.chars().all(|c| c.is_alphanumeric() || "-._".contains(c))
        && port.is_none_or(|p| p.bytes().all(|b| b.is_ascii_digit()) && p.parse::<u16>().is_ok_and(|n| n > 0))
}

/// One address, with at most a subject and a body (no cc, no attachment).
fn draft(rest: &str) -> bool {
    let (address, query) = match rest.split_once('?') {
        Some((address, query)) => (address, Some(query)),
        None => (rest, None),
    };
    let Some((user, host)) = address.split_once('@') else {
        return false;
    };
    !rest.contains('#')
        && !user.is_empty()
        && !user.chars().any(|c| "/:,;?&%".contains(c))
        && !host.is_empty()
        && host.chars().all(|c| c.is_alphanumeric() || "_.-".contains(c))
        && query.is_none_or(|q| {
            q.split('&').all(|field| {
                field
                    .split_once('=')
                    .is_some_and(|(k, _)| matches!(k.to_ascii_lowercase().as_str(), "subject" | "body"))
            })
        })
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The Mac client's cases (InstantClientTests.swift).
    #[test]
    fn only_web_addresses_and_plain_drafts_are_links() {
        for (address, kind) in [
            ("https://example.com", Kind::Url),
            ("http://example.com/a?b=c#d", Kind::Url),
            ("https://web.example.com:8443/", Kind::Url),
            ("mailto:a@example.com?subject=Hi%20there", Kind::Draft),
        ] {
            assert_eq!(link(address).unwrap().unwrap().kind, kind, "{address}");
        }
        for name in [
            "Notepad",
            "File Explorer",
            "Downloads",
            "youtube.com",
            "my notes: today",
        ] {
            assert_eq!(link(name), Ok(None), "{name}");
        }
        for address in [
            "file:///C:/Windows/System32/calc.exe",
            "FILE:///etc/passwd",
            "C:\\Windows\\System32\\cmd.exe",
            "javascript:alert(1)",
            "data:text/html,hello",
            "vbscript:msgbox(1)",
            "ssh://user@example.org",
            "ms-settings:display",
            "shell:startup",
            "search-ms:query=a",
            "vscode://file/tmp/run.sh",
        ] {
            assert_eq!(link(address), Err(SCHEME_REFUSED), "{address}");
        }
        for address in [
            "https:///missing",
            "http://user@example.com",
            "https://user:secret@example.org",
            "https://example.com/%00",
            "https://example.com/%zz",
            "https://example.org/%E2%80%AEfdp.exe",
            "https://example.com:0/",
            "https://example.com:99999/",
            "https://example.com/a b",
            "https://example.com/\"-flag",
            "mailto:a@example.com?attach=example",
            "mailto:a@example.org?cc=b@example.org",
            "mailto:a@example.org,b@example.org",
            "mailto:a@example.com?subject=x%0Aheader",
        ] {
            assert_eq!(link(address), Err(INVALID_URL), "{address}");
        }
        assert_eq!(
            link(&format!("https://example.com/{}", "a".repeat(MAX_LINK_CHARS))),
            Err(INVALID_URL)
        );
    }
}
