//! Starting the brain for the app, as the macOS app does (BrainLaunch.swift):
//! the brain gets the user's keys and the owner token in its environment
//! only, keeps its stdin open to the app (it exits when the app goes, even
//! on a crash), and writes its output to a log the app can explain. A brain
//! that is already listening is used as it is: it gets no keys and no token.
//!
//! What to run is decided here, on any OS; `Supervisor` runs it with std.

use std::collections::BTreeMap;
use std::fs::File;
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::time::{Duration, Instant};

/// How long a starting brain may take to listen (imports, a local model).
pub const START_WAIT: Duration = Duration::from_secs(25);

/// Variables the app sets or must never pass on from its own environment.
pub const OWNER_TOKEN_ENV: &str = "FREEFALL_OWNER_TOKEN";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Python {
    pub path: PathBuf,
    /// The installer's own Python: byte-code is never written next to it.
    pub bundled: bool,
}

/// Which Python runs the brain: the one the installer put next to the app
/// (`<install>\brain\python`), then FREEFALL_PYTHON, then a `.venv` in a
/// folder above the app (a source checkout).
pub fn find_python(exe_dir: &Path, env_python: Option<&str>, exists: impl Fn(&Path) -> bool) -> Option<Python> {
    if let Some(install) = exe_dir.parent() {
        let p = install.join("brain").join("python").join("python.exe");
        if exists(&p) {
            return Some(Python { path: p, bundled: true });
        }
    }
    if let Some(p) = env_python.map(str::trim).filter(|p| !p.is_empty()) {
        let p = PathBuf::from(p);
        if exists(&p) {
            return Some(Python {
                path: p,
                bundled: false,
            });
        }
    }
    exe_dir.ancestors().find_map(|dir| {
        let p = dir.join(".venv").join("Scripts").join("python.exe");
        exists(&p).then_some(Python {
            path: p,
            bundled: false,
        })
    })
}

/// The brain's settings the app passes on its command line.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct BrainSettings {
    /// "vendor:model"; None: the brain's own config decides.
    pub provider: Option<String>,
    pub stt: Option<String>,
    pub stt_language: Option<String>,
}

/// One way to start the brain. Two equal launches mean the running brain
/// can stay; any change (a key, the model) restarts it.
#[derive(Clone, PartialEq, Eq)]
pub struct Launch {
    pub program: PathBuf,
    pub args: Vec<String>,
    /// Set on the brain (over the app's own environment).
    pub env: BTreeMap<String, String>,
    /// Removed from what the brain inherits.
    pub remove: Vec<String>,
}

impl std::fmt::Debug for Launch {
    /// Variable names only: values are keys and the owner token.
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Launch")
            .field("program", &self.program)
            .field("args", &self.args)
            .field("env", &self.env.keys().collect::<Vec<_>>())
            .finish()
    }
}

/// `python -I [-B] -u -m freefall.cli serve --host 127.0.0.1 --port P ...`,
/// with the stored keys, the owner token and the app's own variables.
pub fn launch(python: &Python, port: u16, s: &BrainSettings, keys: &[(&str, String)], owner_token: &str) -> Launch {
    let mut args = vec!["-I".to_string()];
    if python.bundled {
        args.push("-B".into());
    }
    args.push("-u".into());
    for a in ["-m", "freefall.cli", "serve", "--host", "127.0.0.1", "--port"] {
        args.push(a.into());
    }
    args.push(port.to_string());
    for (flag, value) in [
        ("--provider", &s.provider),
        ("--stt", &s.stt),
        ("--stt-language", &s.stt_language),
    ] {
        if let Some(v) = value.as_deref().map(str::trim).filter(|v| !v.is_empty()) {
            args.push(flag.into());
            args.push(v.into());
        }
    }
    let mut env = BTreeMap::new();
    for (name, value) in keys {
        env.insert(name.to_string(), value.clone());
    }
    // Names only: the brain says which keys came from the app.
    let names: Vec<&str> = keys.iter().map(|(n, _)| *n).collect();
    env.insert("FREEFALL_APP_KEYS".into(), names.join(","));
    env.insert(OWNER_TOKEN_ENV.into(), owner_token.into());
    env.insert("FREEFALL_EXIT_WITH_APP".into(), "1".into());
    env.insert("PYTHONUNBUFFERED".into(), "1".into());
    env.insert("PYTHONIOENCODING".into(), "utf-8".into());
    Launch {
        program: python.path.clone(),
        args,
        env,
        remove: Vec::new(),
    }
}

/// The end of the brain's log as one plain sentence, for a brain that
/// stopped or never listened. Keys never appear in it.
pub fn explain(log: &str, port: u16, secrets: &[&str]) -> String {
    let lines: Vec<&str> = log.lines().map(str::trim).filter(|l| !l.is_empty()).collect();
    let tail = &lines[lines.len().saturating_sub(40)..];
    let said = if tail
        .iter()
        .any(|l| l.contains("10048") || l.contains("address already in use") || l.contains("Address already in use"))
    {
        format!("another program already uses port {port}")
    } else if let Some(l) = tail.iter().rev().find(|l| l.starts_with("error:")) {
        l.trim_start_matches("error:").trim().to_string()
    } else if let Some(l) = tail.iter().rev().find(|l| is_exception(l)) {
        l.to_string()
    } else if let Some(l) = tail.last() {
        l.to_string()
    } else {
        "it wrote nothing".to_string()
    };
    let mut said = redact(&said, secrets);
    if said.chars().count() > 300 {
        said = said.chars().take(300).collect::<String>() + "\u{2026}";
    }
    format!("The brain stopped: {said}")
}

/// "ValueError: ..." or "freefall.config.ConfigError: ..."
fn is_exception(line: &str) -> bool {
    let Some((name, _)) = line.split_once(": ") else {
        return false;
    };
    !name.contains(' ')
        && (name.ends_with("Error") || name.ends_with("Exception") || name.ends_with("Interrupt"))
        && name.chars().all(|c| c.is_ascii_alphanumeric() || c == '.' || c == '_')
}

/// Stored keys and anything shaped like one (sk-..., AIza..., long tokens).
pub fn redact(text: &str, secrets: &[&str]) -> String {
    let mut out = text.to_string();
    for s in secrets.iter().filter(|s| s.len() >= 8) {
        out = out.replace(s, "[key]");
    }
    out.split(' ')
        .map(|w| {
            let bare = w.trim_matches(|c: char| !c.is_ascii_alphanumeric() && c != '-' && c != '_');
            let keyish = bare.len() >= 20
                && bare.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '_')
                && bare.chars().any(|c| c.is_ascii_digit())
                && bare.chars().any(|c| c.is_ascii_alphabetic());
            if keyish || bare.starts_with("sk-") && bare.len() > 8 {
                w.replace(bare, "[key]")
            } else {
                w.to_string()
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

/// Something answers on the loopback port.
pub fn listening(port: u16) -> bool {
    let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    TcpStream::connect_timeout(&addr, Duration::from_millis(300)).is_ok()
}

/// What `Supervisor::ensure` found or did.
#[derive(Debug, PartialEq, Eq)]
pub enum Started {
    /// The brain this app started, already running with this launch.
    Running,
    /// Started now (or restarted for new settings).
    Started,
    /// Another brain listens on the port: used as it is, with no keys.
    External,
}

/// The brain this app started, if any.
pub struct Supervisor {
    child: Option<(Child, ChildStdin, Launch)>,
    pub log: PathBuf,
}

impl Supervisor {
    pub fn new(log: PathBuf) -> Supervisor {
        Supervisor { child: None, log }
    }

    /// The owner token of the running brain this app started.
    pub fn owner_token(&self) -> Option<&str> {
        self.child
            .as_ref()
            .and_then(|(_, _, l)| l.env.get(OWNER_TOKEN_ENV).map(String::as_str))
    }

    fn running(&mut self) -> bool {
        match self.child.as_mut() {
            Some((child, _, _)) => matches!(child.try_wait(), Ok(None)),
            None => false,
        }
    }

    /// Make sure a brain answers on `port`, started with `want` if this app
    /// has to start it.
    pub fn ensure(&mut self, port: u16, want: &Launch, secrets: &[&str]) -> Result<Started, String> {
        if self.running() {
            if self.child.as_ref().is_some_and(|(_, _, l)| l == want) {
                return Ok(Started::Running);
            }
            self.stop(); // new keys or settings
        } else {
            self.child = None;
            if listening(port) {
                return Ok(Started::External);
            }
        }
        self.start(want)?;
        let deadline = Instant::now() + START_WAIT;
        loop {
            if listening(port) {
                return Ok(Started::Started);
            }
            let exited = match self.child.as_mut() {
                Some((child, _, _)) => !matches!(child.try_wait(), Ok(None)),
                None => true,
            };
            if exited || Instant::now() >= deadline {
                let log = std::fs::read_to_string(&self.log).unwrap_or_default();
                self.stop();
                let why = explain(&log, port, secrets);
                return Err(if exited {
                    why
                } else {
                    format!("The brain did not start within {} s. {why}", START_WAIT.as_secs())
                });
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }

    fn start(&mut self, l: &Launch) -> Result<(), String> {
        if let Some(dir) = self.log.parent() {
            std::fs::create_dir_all(dir).map_err(|e| format!("could not create {}: {e}", dir.display()))?;
        }
        let out = File::create(&self.log).map_err(|e| format!("could not write {}: {e}", self.log.display()))?;
        let err = out.try_clone().map_err(|e| e.to_string())?;
        let mut cmd = Command::new(&l.program);
        cmd.args(&l.args)
            .stdin(Stdio::piped())
            .stdout(Stdio::from(out))
            .stderr(Stdio::from(err));
        for name in &l.remove {
            cmd.env_remove(name);
        }
        cmd.env_remove(OWNER_TOKEN_ENV).envs(&l.env);
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("could not start the brain ({}): {e}", l.program.display()))?;
        let stdin = child.stdin.take().ok_or("the brain has no stdin")?;
        self.child = Some((child, stdin, l.clone()));
        Ok(())
    }

    /// Close the brain's stdin (it exits on its own), then end it after 3 s.
    pub fn stop(&mut self) {
        if let Some((mut child, stdin, _)) = self.child.take() {
            drop(stdin);
            let deadline = Instant::now() + Duration::from_secs(3);
            while Instant::now() < deadline {
                if !matches!(child.try_wait(), Ok(None)) {
                    return;
                }
                std::thread::sleep(Duration::from_millis(50));
            }
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

impl Drop for Supervisor {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_installers_python_comes_first_then_the_variable_then_a_checkout() {
        let all = |_: &Path| true;
        let exe = Path::new(r"C:\Program Files\Freefall\bin");
        let p = find_python(exe, Some(r"D:\py\python.exe"), all).unwrap();
        assert_eq!(p.path, Path::new(r"C:\Program Files\Freefall\brain\python\python.exe"));
        assert!(p.bundled);

        let not_bundled = |p: &Path| !p.to_string_lossy().contains("brain");
        let p = find_python(exe, Some(r" D:\py\python.exe "), not_bundled).unwrap();
        assert_eq!(p.path, Path::new(r"D:\py\python.exe"));
        assert!(!p.bundled);

        let venv = |p: &Path| p == Path::new(r"D:\vijjupro\.venv\Scripts\python.exe");
        let checkout = Path::new(r"D:\vijjupro\clients\target\debug");
        assert_eq!(
            find_python(checkout, Some(""), venv).unwrap().path,
            Path::new(r"D:\vijjupro\.venv\Scripts\python.exe")
        );
        assert_eq!(find_python(checkout, None, |_| false), None);
    }

    #[test]
    fn the_launch_carries_keys_and_token_in_the_environment_only() {
        let py = Python {
            path: "python.exe".into(),
            bundled: true,
        };
        let s = BrainSettings {
            provider: Some("openai:gpt-5.5".into()),
            stt: Some(" ".into()),
            stt_language: None,
        };
        let keys = [("OPENAI_API_KEY", "sk-secret-1".to_string())];
        let l = launch(&py, 8765, &s, &keys, "t".repeat(64).as_str());
        assert_eq!(
            l.args.join(" "),
            "-I -B -u -m freefall.cli serve --host 127.0.0.1 --port 8765 --provider openai:gpt-5.5"
        );
        assert!(!l.args.iter().any(|a| a.contains("sk-") || a.contains("ttt")));
        assert_eq!(l.env["OPENAI_API_KEY"], "sk-secret-1");
        assert_eq!(l.env["FREEFALL_APP_KEYS"], "OPENAI_API_KEY");
        assert_eq!(l.env[OWNER_TOKEN_ENV].len(), 64);
        assert_eq!(l.env["FREEFALL_EXIT_WITH_APP"], "1");
        let shown = format!("{l:?}");
        assert!(!shown.contains("sk-secret") && !shown.contains("tttt"), "{shown}");

        let dev = Python {
            path: "python.exe".into(),
            bundled: false,
        };
        assert!(
            !launch(&dev, 9000, &BrainSettings::default(), &[], "x")
                .args
                .contains(&"-B".to_string())
        );
        // A new key is a new launch: the brain restarts with it.
        let other = [("OPENAI_API_KEY", "sk-secret-2".to_string())];
        assert_ne!(l, launch(&py, 8765, &s, &other, "t".repeat(64).as_str()));
    }

    #[test]
    fn a_failed_start_is_said_in_one_sentence_without_keys() {
        let log = "freefall 0.2 (python 3.13)\nTraceback (most recent call last):\n  File \"x.py\", line 1\n\
                   ValueError: bad key sk-proj-abcdefghij1234567890 for openai\n";
        assert_eq!(
            explain(log, 8765, &[]),
            "The brain stopped: ValueError: bad key [key] for openai"
        );
        let log = "note: x\nerror: unknown provider 'nope:1'\n";
        assert_eq!(explain(log, 8765, &[]), "The brain stopped: unknown provider 'nope:1'");
        let log = "OSError: [WinError 10048] Only one usage of each socket address\n";
        assert_eq!(
            explain(log, 8765, &[]),
            "The brain stopped: another program already uses port 8765"
        );
        assert_eq!(explain("", 1, &[]), "The brain stopped: it wrote nothing");
        let log = "something mentions my-own-key-value here\n";
        assert_eq!(
            explain(log, 1, &["my-own-key-value"]),
            "The brain stopped: something mentions [key] here"
        );
    }

    #[test]
    fn an_external_brain_is_used_as_it_is() {
        let listener = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let mut s = Supervisor::new(std::env::temp_dir().join("freefall-test-unused.log"));
        let l = launch(
            &Python {
                path: "does-not-exist.exe".into(),
                bundled: false,
            },
            port,
            &BrainSettings::default(),
            &[],
            "x",
        );
        assert_eq!(s.ensure(port, &l, &[]), Ok(Started::External));
        assert_eq!(s.owner_token(), None, "no token for a brain this app did not start");
    }

    #[test]
    fn a_brain_that_cannot_start_says_why() {
        let port = {
            let l = std::net::TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
            l.local_addr().unwrap().port()
        };
        let log = std::env::temp_dir().join(format!("freefall-test-{}.log", std::process::id()));
        let mut s = Supervisor::new(log.clone());
        let l = launch(
            &Python {
                path: "does-not-exist-freefall.exe".into(),
                bundled: false,
            },
            port,
            &BrainSettings::default(),
            &[],
            "x",
        );
        let err = s.ensure(port, &l, &[]).unwrap_err();
        assert!(err.starts_with("could not start the brain"), "{err}");
        let _ = std::fs::remove_file(log);
    }
}
