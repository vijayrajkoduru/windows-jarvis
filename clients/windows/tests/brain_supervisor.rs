//! The app's brain supervisor with the real brain (FREEFALL_PYTHON, a Python
//! with the brain installed) and the scripted fake model: no key, no
//! network beyond 127.0.0.1. Elsewhere it returns at once.

use std::path::PathBuf;
use std::time::Duration;

use freefall_client_core::auth;
use freefall_client_core::fakes;
use freefall_client_core::protocol::Mode;
use freefall_client_core::session::OwnerToken;
use freefall_client_core::transport::WsTransport;
use freefall_client_core::{Client, ClientConfig};
use freefall_windows::CLIENT_NAME;
use freefall_windows::brain_launch::{BrainSettings, Python, Started, Supervisor, launch, listening};

fn python() -> Option<Python> {
    match std::env::var("FREEFALL_PYTHON") {
        Ok(p) if !p.trim().is_empty() => Some(Python {
            path: PathBuf::from(p),
            bundled: false,
        }),
        _ => {
            eprintln!("skipped: set FREEFALL_PYTHON to a Python with the brain installed");
            None
        }
    }
}

fn free_port() -> u16 {
    let l = std::net::TcpListener::bind(("127.0.0.1", 0)).unwrap();
    l.local_addr().unwrap().port()
}

#[test]
fn the_app_starts_its_brain_drives_as_its_owner_and_ends_it() {
    let Some(py) = python() else { return };
    let port = free_port();
    let log = std::env::temp_dir().join(format!("freefall-supervisor-{}.log", std::process::id()));
    let token = auth::new_nonce().unwrap();
    let settings = BrainSettings {
        provider: Some("fake:demo".into()),
        stt: Some("fake:search".into()),
        stt_language: None,
    };
    let want = launch(&py, port, &settings, &[], &token);
    let mut sup = Supervisor::new(log.clone());
    assert_eq!(sup.ensure(port, &want, &[]), Ok(Started::Started));
    assert_eq!(
        sup.ensure(port, &want, &[]),
        Ok(Started::Running),
        "the same launch keeps it"
    );
    assert_eq!(sup.owner_token(), Some(token.as_str()));

    // The owner may drive without drive_allowed in any config.
    let url = format!("ws://127.0.0.1:{port}/v1/session");
    let t = WsTransport::connect(&url, Duration::from_secs(5)).unwrap();
    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = Mode::Drive;
    cfg.drive_consent = true;
    cfg.owner_token = Some(OwnerToken(token.clone()));
    let mut c = Client::new(cfg, t, fakes::backends(None).0);
    c.start(Duration::from_secs(5)).expect("the brain's owner may drive");
    drop(c);

    // New settings restart it, with a new owner token.
    let token2 = auth::new_nonce().unwrap();
    let other = BrainSettings {
        provider: Some("fake:search".into()),
        ..settings
    };
    let want2 = launch(&py, port, &other, &[], &token2);
    assert_eq!(sup.ensure(port, &want2, &[]), Ok(Started::Started));
    assert_eq!(sup.owner_token(), Some(token2.as_str()));

    sup.stop();
    assert!(!listening(port), "closing its stdin ended the brain");
    let text = std::fs::read_to_string(&log).unwrap();
    assert!(
        !text.contains(&token) && !text.contains(&token2),
        "the token is never logged"
    );
    let _ = std::fs::remove_file(log);
}
