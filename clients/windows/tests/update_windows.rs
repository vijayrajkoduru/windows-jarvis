//! The tray app's updates end to end, on this PC only: a fake GitHub on
//! 127.0.0.1 (tests/fake_github.py) publishes Freefall 9.9.9 for windows-x64
//! with a manifest signed by a key made for this run, and the app's own
//! update code (`win::update`) asks the real brain to check and download it.
//! A real, empty, unsigned MSI stands in for the installer. Then the served
//! installer is changed and the download must be refused, leaving no file.
//! Nothing is installed: `win::update::install` is never called.
//!
//! Runs when FREEFALL_PYTHON points at a Python with the brain installed
//! (the checkout's .venv); skipped otherwise.

#![cfg(windows)]

use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use freefall_windows::app_update::Check;
use freefall_windows::brain_launch::Python;
use freefall_windows::win::update;

struct Server(Child);

impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn run(python: &Path, args: &[&str]) {
    let ok = Command::new(python)
        .arg("-I")
        .args(args)
        .stdout(Stdio::null())
        .status()
        .unwrap()
        .success();
    assert!(ok, "{args:?}");
}

/// An empty Windows Installer database: a real .msi with no signature.
fn empty_msi(path: &Path) {
    let script = format!(
        "$i = New-Object -ComObject WindowsInstaller.Installer; $d = $i.OpenDatabase('{}', 3); $d.Commit()",
        path.display()
    );
    let ok = Command::new("powershell.exe")
        .args(["-NoProfile", "-NonInteractive", "-Command", &script])
        .status()
        .unwrap()
        .success();
    assert!(ok && path.exists(), "could not make {}", path.display());
}

#[test]
fn a_signed_release_downloads_and_a_changed_installer_is_refused() {
    let Ok(py) = std::env::var("FREEFALL_PYTHON") else {
        eprintln!("skipped: set FREEFALL_PYTHON to a Python with the brain installed");
        return;
    };
    let python = PathBuf::from(py);
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let fake = root.join("tests").join("fake_github.py");
    let fake = fake.to_str().unwrap();
    let work = std::env::temp_dir().join(format!("freefall-update-e2e-{}", std::process::id()));
    let _ = std::fs::remove_dir_all(&work);
    std::fs::create_dir_all(&work).unwrap();
    let p = |n: &str| work.join(n).display().to_string();

    let msi = work.join("Freefall-windows-x64.msi");
    empty_msi(&msi);
    run(
        &python,
        &[fake, "keygen", "--private", &p("key.b64"), "--public", &p("keys.json")],
    );
    let asset = format!("windows-x64={}", msi.display());
    run(
        &python,
        &[
            fake,
            "release",
            "--dir",
            &p("feed"),
            "--version",
            "9.9.9",
            "--asset",
            &asset,
            "--key",
            &p("key.b64"),
        ],
    );
    let _server = Server(
        Command::new(&python)
            .args(["-I", fake, "serve", "--dir", &p("feed"), "--port-file", &p("port")])
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .unwrap(),
    );
    let deadline = Instant::now() + Duration::from_secs(20);
    let port = loop {
        if let Ok(s) = std::fs::read_to_string(work.join("port"))
            && !s.trim().is_empty()
        {
            break s.trim().to_string();
        }
        assert!(Instant::now() < deadline, "the fake GitHub did not start");
        std::thread::sleep(Duration::from_millis(100));
    };
    // SAFETY: this test binary runs this one test, and no other thread reads
    // the environment while it is set; the brain's children inherit it.
    unsafe {
        std::env::set_var("FREEFALL_UPDATE_TEST_FEED", format!("http://127.0.0.1:{port}"));
        std::env::set_var("FREEFALL_UPDATE_TEST_KEYS", work.join("keys.json"));
    }
    let brain = Python {
        path: python.clone(),
        bundled: false,
    };

    match update::check(&brain) {
        Check::Available {
            version,
            notes_url,
            size,
            ..
        } => {
            assert_eq!(version, "9.9.9");
            assert_eq!(size, std::fs::metadata(&msi).unwrap().len());
            assert_eq!(notes_url, None, "a page off GitHub is never offered");
        }
        other => panic!("expected 9.9.9 to be offered: {other:?}"),
    }

    let dir = work.join("updates");
    let mut seen = Vec::new();
    let d = update::download(&brain, &dir, |p| seen.push(p)).unwrap();
    assert_eq!(d.path, dir.join("Freefall-windows-x64.msi"));
    assert_eq!(d.version, "9.9.9");
    assert_eq!(d.publisher, None);
    assert_eq!(std::fs::read(&d.path).unwrap(), std::fs::read(&msi).unwrap());
    assert_eq!(seen.last(), Some(&100), "progress reached the end: {seen:?}");

    // The served installer changes after the manifest was signed.
    std::fs::remove_file(&d.path).unwrap();
    let served = work.join("feed").join("v9.9.9").join("Freefall-windows-x64.msi");
    let mut bytes = std::fs::read(&served).unwrap();
    let last = bytes.len() - 1;
    bytes[last] ^= 0xFF;
    std::fs::write(&served, bytes).unwrap();
    let err = update::download(&brain, &dir, |_| {}).unwrap_err();
    assert!(err.contains("SHA-256"), "{err}");
    let left: Vec<_> = std::fs::read_dir(&dir).unwrap().collect();
    assert!(left.is_empty(), "a refused download leaves nothing: {left:?}");

    drop(_server);
    let _ = std::fs::remove_dir_all(&work);
}
