//! Updates for the tray app, on any OS; `win::app` runs them.
//!
//! The brain finds and proves a release: `freefall update check|download
//! --json` (src/freefall/update.py) asks GitHub, verifies the release's
//! manifest against the Ed25519 key shipped in this build, and keeps the
//! installer only when its size and SHA-256 match that manifest. This module
//! reads those answers and decides what the app may run: only an `.msi` the
//! brain kept in the app's own updates folder under the manifest's name, and,
//! when the manifest names a publisher, only an installer whose Authenticode
//! signature is valid and made by exactly that publisher.

use std::path::{Path, PathBuf};

use serde_json::Value;

/// What a check found.
#[derive(Clone, Debug, PartialEq)]
pub enum Check {
    /// A verified, newer release for this PC.
    Available {
        current: String,
        version: String,
        /// The release's page on GitHub (https only).
        notes_url: Option<String>,
        size: u64,
    },
    UpToDate(String),
    /// No update key in this build, no build for this PC, or a refusal or
    /// failure: said as the brain said it, with the releases page to offer.
    Unavailable {
        message: String,
        releases_url: Option<String>,
    },
}

/// A downloaded installer the brain verified against the signed manifest.
#[derive(Clone, Debug, PartialEq)]
pub struct Downloaded {
    pub version: String,
    pub path: PathBuf,
    /// The Authenticode signer the manifest requires; None: it names none.
    pub publisher: Option<String>,
}

/// `python -I [-B] -m freefall.cli update ...` for the brain's Python.
fn brain_args(bundled: bool, rest: &[&str]) -> Vec<String> {
    let mut a = vec!["-I".to_string()];
    if bundled {
        a.push("-B".into()); // nothing is written next to the installed Python
    }
    for s in ["-m", "freefall.cli", "update"].iter().chain(rest) {
        a.push((*s).into());
    }
    a
}

pub fn check_args(bundled: bool) -> Vec<String> {
    brain_args(bundled, &["check", "--json"])
}

pub fn download_args(bundled: bool, dir: &Path) -> Vec<String> {
    let mut a = brain_args(bundled, &["download", "--json", "--progress", "--to"]);
    a.push(dir.display().to_string());
    a
}

/// The brain prints one JSON object on stdout; the last one counts.
fn answer(stdout: &str) -> Option<serde_json::Map<String, Value>> {
    stdout
        .lines()
        .rev()
        .find_map(|l| serde_json::from_str::<Value>(l.trim()).ok())
        .and_then(|v| match v {
            Value::Object(m) => Some(m),
            _ => None,
        })
}

fn text(m: &serde_json::Map<String, Value>, k: &str) -> Option<String> {
    m.get(k).and_then(Value::as_str).map(str::to_string)
}

/// A link the app may open: a GitHub page over HTTPS, nothing else.
pub fn web_url(u: &str) -> Option<String> {
    let rest = u.strip_prefix("https://github.com/")?;
    let ok = !rest.is_empty()
        && u.len() <= 300
        && u.chars()
            .all(|c| c.is_ascii_graphic() && !matches!(c, '"' | '<' | '>' | '\\' | '`' | '^'));
    ok.then(|| u.to_string())
}

const UNREADABLE: &str = "The brain's update check gave no answer this app can read.";

pub fn parse_check(stdout: &str) -> Check {
    let Some(m) = answer(stdout) else {
        return Check::Unavailable {
            message: UNREADABLE.into(),
            releases_url: None,
        };
    };
    let releases_url = text(&m, "releases_url").and_then(|u| web_url(&u));
    match text(&m, "status").as_deref() {
        Some("available") => {
            let size = m
                .get("asset")
                .and_then(|a| a.get("size"))
                .and_then(Value::as_u64)
                .unwrap_or(0);
            match (text(&m, "current"), text(&m, "version")) {
                (Some(current), Some(version)) => Check::Available {
                    current,
                    version,
                    notes_url: text(&m, "notes_url").and_then(|u| web_url(&u)),
                    size,
                },
                _ => Check::Unavailable {
                    message: UNREADABLE.into(),
                    releases_url,
                },
            }
        }
        Some("up_to_date") => Check::UpToDate(match text(&m, "current") {
            Some(v) => format!("Freefall is up to date ({v})."),
            None => "Freefall is up to date.".into(),
        }),
        _ => Check::Unavailable {
            message: text(&m, "error")
                .or_else(|| text(&m, "message"))
                .unwrap_or_else(|| UNREADABLE.into()),
            releases_url,
        },
    }
}

/// The verified installer, or why there is none. `dir` is the folder the
/// download was asked to use: a path elsewhere, a name that is not the
/// manifest's, or anything but an .msi is refused.
pub fn parse_download(stdout: &str, dir: &Path) -> Result<Downloaded, String> {
    let m = answer(stdout).ok_or(UNREADABLE)?;
    if text(&m, "status").as_deref() != Some("downloaded") {
        return Err(text(&m, "error")
            .or_else(|| text(&m, "message"))
            .unwrap_or_else(|| UNREADABLE.into()));
    }
    let asset = m.get("asset").and_then(Value::as_object).ok_or(UNREADABLE)?;
    let name = text(asset, "name").ok_or(UNREADABLE)?;
    let path = PathBuf::from(text(&m, "path").ok_or(UNREADABLE)?);
    let plain = !name.is_empty()
        && name
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-'))
        && !name.starts_with('.');
    if !plain || path != dir.join(&name) {
        return Err("The brain kept the update somewhere this app did not ask for, so it was not run.".into());
    }
    if !name.to_ascii_lowercase().ends_with(".msi") {
        return Err(format!(
            "The update for this PC is {name}, not a Windows installer (.msi), so it was not run."
        ));
    }
    Ok(Downloaded {
        version: text(&m, "version").ok_or(UNREADABLE)?,
        path,
        publisher: asset.get("publisher").and_then(Value::as_str).map(str::to_string),
    })
}

/// Percent done from one `--progress` line on the brain's stderr.
pub fn progress(line: &str) -> Option<u8> {
    let v: Value = serde_json::from_str(line.trim()).ok()?;
    let got = v.get("progress")?.as_u64()?;
    let total = v.get("total")?.as_u64()?.max(1);
    Some((got.min(total) * 100 / total) as u8)
}

/// The installer's Authenticode signer, as Windows reports it.
#[derive(Clone, Debug, PartialEq)]
pub enum Signature {
    /// Valid, made by the certificate with this name.
    Signed(String),
    Unsigned,
    /// Present and not valid (tampered, expired without a timestamp, revoked).
    Invalid(String),
}

/// May this installer run? The manifest is already proven; a publisher it
/// names must be the installer's valid signer, exactly.
pub fn signer_ok(want: Option<&str>, got: &Signature) -> Result<(), String> {
    match (want, got) {
        (_, Signature::Invalid(why)) => Err(format!(
            "The installer's signature is not valid ({why}), so it was not run."
        )),
        (None, _) => Ok(()),
        (Some(p), Signature::Signed(name)) if name == p => Ok(()),
        (Some(p), Signature::Signed(name)) => Err(format!(
            "The installer is signed by \u{201c}{name}\u{201d}, not \u{201c}{p}\u{201d} as the release says, so it was not run."
        )),
        (Some(p), Signature::Unsigned) => Err(format!(
            "The installer is not signed, but the release says {p} signs it, so it was not run."
        )),
    }
}

/// "45.2 MB" for the update form.
pub fn size_words(bytes: u64) -> String {
    if bytes >= 1_000_000 {
        format!("{:.1} MB", bytes as f64 / 1_000_000.0)
    } else {
        format!("{} KB", bytes.div_ceil(1000).max(1))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_brain_is_asked_with_its_own_python_flags() {
        assert_eq!(check_args(true).join(" "), "-I -B -m freefall.cli update check --json");
        assert_eq!(
            download_args(false, Path::new(r"C:\Users\u\AppData\Local\Freefall\Updates")).join(" "),
            r"-I -m freefall.cli update download --json --progress --to C:\Users\u\AppData\Local\Freefall\Updates"
        );
    }

    #[test]
    fn a_check_says_what_it_found() {
        let out = r#"{"asset": {"name": "Freefall-windows-x64.msi", "publisher": null, "sha256": "ab", "size": 45200000, "team_id": null}, "current": "0.2.0", "notes_url": "https://github.com/walidboulanouar/freefall/releases/tag/v0.3.0", "platform": "windows-x64", "published": "", "releases_url": "https://github.com/walidboulanouar/freefall/releases", "status": "available", "tag": "v0.3.0", "version": "0.3.0"}"#;
        assert_eq!(
            parse_check(&format!("note: x\n{out}\n")),
            Check::Available {
                current: "0.2.0".into(),
                version: "0.3.0".into(),
                notes_url: Some("https://github.com/walidboulanouar/freefall/releases/tag/v0.3.0".into()),
                size: 45_200_000,
            }
        );
        assert_eq!(
            parse_check(r#"{"status": "up_to_date", "current": "0.2.0", "message": "Freefall is up to date."}"#),
            Check::UpToDate("Freefall is up to date (0.2.0).".into())
        );
        let no_key = r#"{"status": "no_key", "message": "This build has no update key.", "releases_url": "https://github.com/walidboulanouar/freefall/releases"}"#;
        assert_eq!(
            parse_check(no_key),
            Check::Unavailable {
                message: "This build has no update key.".into(),
                releases_url: Some("https://github.com/walidboulanouar/freefall/releases".into()),
            }
        );
        let err = r#"{"status": "error", "error": "GitHub is limiting requests right now.", "releases_url": "http://evil.example/x"}"#;
        assert_eq!(
            parse_check(err),
            Check::Unavailable {
                message: "GitHub is limiting requests right now.".into(),
                releases_url: None,
            },
            "only GitHub pages over HTTPS are opened"
        );
        assert!(matches!(parse_check("Traceback ..."), Check::Unavailable { .. }));
    }

    #[test]
    fn only_github_pages_are_opened() {
        assert!(web_url("https://github.com/o/r/releases").is_some());
        for bad in [
            "http://github.com/o/r",
            "https://github.com.evil.example/x",
            "https://github.com/",
            "file:///C:/Windows/System32/calc.exe",
            "https://github.com/o/r\" & calc",
            "C:\\Windows\\notepad.exe",
        ] {
            assert_eq!(web_url(bad), None, "{bad}");
        }
    }

    fn downloaded(dir: &Path, name: &str, path: &Path, publisher: &str) -> String {
        serde_json::json!({
            "status": "downloaded",
            "version": "0.3.0",
            "path": path.display().to_string(),
            "asset": {"name": name, "size": 10, "sha256": "ab", "team_id": null,
                      "publisher": if publisher.is_empty() { Value::Null } else { Value::from(publisher) }},
            "releases_url": "https://github.com/o/r/releases",
            "dir": dir.display().to_string(),
        })
        .to_string()
    }

    #[test]
    fn only_an_msi_the_brain_kept_in_our_folder_runs() {
        let dir = Path::new(r"C:\Users\u\AppData\Local\Freefall\Updates");
        let msi = dir.join("Freefall-windows-x64.msi");
        let ok = parse_download(&downloaded(dir, "Freefall-windows-x64.msi", &msi, "Freefall Ltd"), dir).unwrap();
        assert_eq!(ok.path, msi);
        assert_eq!(ok.version, "0.3.0");
        assert_eq!(ok.publisher.as_deref(), Some("Freefall Ltd"));
        assert_eq!(
            parse_download(&downloaded(dir, "Freefall-windows-x64.msi", &msi, ""), dir)
                .unwrap()
                .publisher,
            None
        );

        let elsewhere = Path::new(r"C:\Temp\Freefall-windows-x64.msi");
        assert!(parse_download(&downloaded(dir, "Freefall-windows-x64.msi", elsewhere, ""), dir).is_err());
        let exe = dir.join("setup.exe");
        assert!(
            parse_download(&downloaded(dir, "setup.exe", &exe, ""), dir)
                .unwrap_err()
                .contains("not a Windows installer")
        );
        let climb = dir.join(r"..\x.msi");
        assert!(parse_download(&downloaded(dir, r"..\x.msi", &climb, ""), dir).is_err());
        let refused = r#"{"status": "error", "error": "The download does not match the signed manifest (SHA-256), so it was refused and deleted."}"#;
        assert!(parse_download(refused, dir).unwrap_err().contains("SHA-256"));
    }

    #[test]
    fn a_named_publisher_must_be_the_valid_signer() {
        let signed = |n: &str| Signature::Signed(n.into());
        assert_eq!(signer_ok(None, &Signature::Unsigned), Ok(()));
        assert_eq!(signer_ok(None, &signed("Anyone")), Ok(()));
        assert_eq!(signer_ok(Some("Freefall Ltd"), &signed("Freefall Ltd")), Ok(()));
        assert!(signer_ok(Some("Freefall Ltd"), &signed("Freefall Ltd.")).is_err());
        assert!(signer_ok(Some("Freefall Ltd"), &signed("freefall ltd")).is_err());
        assert!(signer_ok(Some("Freefall Ltd"), &Signature::Unsigned).is_err());
        assert!(signer_ok(None, &Signature::Invalid("0x80096010".into())).is_err());
    }

    #[test]
    fn progress_and_sizes_read_plainly() {
        assert_eq!(progress(r#"{"progress": 50, "total": 200}"#), Some(25));
        assert_eq!(progress(r#"{"progress": 300, "total": 200}"#), Some(100));
        assert_eq!(progress("note: x"), None);
        assert_eq!(size_words(45_200_000), "45.2 MB");
        assert_eq!(size_words(1), "1 KB");
    }
}
