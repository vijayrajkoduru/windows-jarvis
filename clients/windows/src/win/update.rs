//! Updates for the tray app: the brain checks and downloads (`app_update`
//! says why each answer is trusted), Windows checks the installer's signer,
//! and Windows Installer runs it.

use std::io::{BufRead, BufReader, Read};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use windows::Win32::System::SystemInformation::GetSystemDirectoryW;

use crate::app_update::{self, Check, Downloaded};
use crate::brain_launch::{OWNER_TOKEN_ENV, Python};

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// The brain's Python with no window, no stdin, and nothing of the app's
/// own secrets (it never holds the token; this makes sure).
fn brain(python: &Python, args: &[String]) -> Command {
    let mut c = Command::new(&python.path);
    c.args(args)
        .stdin(Stdio::null())
        .env("PYTHONIOENCODING", "utf-8")
        .env_remove(OWNER_TOKEN_ENV)
        .creation_flags(CREATE_NO_WINDOW);
    c
}

/// One question to GitHub, through the brain.
pub fn check(python: &Python) -> Check {
    match brain(python, &app_update::check_args(python.bundled))
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .output()
    {
        Ok(out) => app_update::parse_check(&String::from_utf8_lossy(&out.stdout)),
        Err(e) => Check::Unavailable {
            message: format!("Could not run the brain's update check: {e}"),
            releases_url: None,
        },
    }
}

/// Download into `dir`, proven against the signed manifest by the brain and
/// against the manifest's publisher here. `progress` gets each percent.
pub fn download(python: &Python, dir: &Path, mut progress: impl FnMut(u8)) -> Result<Downloaded, String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("could not create {}: {e}", dir.display()))?;
    let mut child = brain(python, &app_update::download_args(python.bundled, dir))
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Could not run the brain's update download: {e}"))?;
    // stdout is one short JSON line, so reading stderr first cannot block on it.
    if let Some(err) = child.stderr.take() {
        for line in BufReader::new(err).lines().map_while(Result::ok) {
            if let Some(p) = app_update::progress(&line) {
                progress(p);
            }
        }
    }
    let mut out = String::new();
    if let Some(mut o) = child.stdout.take() {
        let _ = o.read_to_string(&mut out);
    }
    let _ = child.wait();
    let d = app_update::parse_download(&out, dir)?;
    app_update::signer_ok(d.publisher.as_deref(), &super::authenticode::signature(&d.path))?;
    Ok(d)
}

/// System32, from Windows itself rather than PATH.
fn system_dir() -> Result<PathBuf, String> {
    let mut buf = [0u16; 512];
    // SAFETY: writes at most buf.len() UTF-16 units into buf.
    let n = unsafe { GetSystemDirectoryW(Some(&mut buf)) } as usize;
    if n == 0 || n >= buf.len() {
        return Err("could not find the Windows system folder".into());
    }
    Ok(PathBuf::from(String::from_utf16_lossy(&buf[..n])))
}

/// Start Windows Installer on the verified package, with its own window:
/// the user sees its pages and approves the change as administrator.
pub fn install(msi: &Path) -> Result<(), String> {
    let msiexec = system_dir()?.join("msiexec.exe");
    Command::new(&msiexec)
        .arg("/i")
        .arg(msi)
        .spawn()
        .map(|_| ())
        .map_err(|e| format!("could not start the installer: {e}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn msiexec_comes_from_the_system_folder() {
        let dir = system_dir().unwrap();
        assert!(dir.join("msiexec.exe").exists(), "{}", dir.display());
        assert!(dir.ends_with("System32") || dir.ends_with("system32"));
    }
}
