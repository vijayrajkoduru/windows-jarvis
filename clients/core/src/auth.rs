//! Mutual authentication with the brain (the brain's side is
//! `src/freefall/server/auth.py`).
//!
//! The brain writes a random 32-byte key to `~/.freefall/brain-<port>.json`,
//! readable only by the user. In the WebSocket handshake this client sends a
//! random nonce; the brain answers with HMAC-SHA256(key, "freefall-brain:" +
//! nonce) and a challenge of its own. The client checks that proof before it
//! sends anything, so a program squatting on the port gets no frames and no
//! commands run from it. The client then answers the challenge with
//! HMAC-SHA256(key, "freefall-client:" + challenge) in `session.create`
//! (`client_proof`), which the brain requires on Windows and Linux. The key
//! never crosses the wire.

use std::path::{Path, PathBuf};

use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;

pub const NONCE_HEADER: &str = "X-Freefall-Nonce";
pub const PROOF_HEADER: &str = "X-Freefall-Proof";
pub const CHALLENGE_HEADER: &str = "X-Freefall-Challenge";
pub const CLIENT_PROOF_FIELD: &str = "client_proof";

type HmacSha256 = Hmac<Sha256>;

pub type Key = [u8; 32];

/// The user's home folder, as the brain's `Path.home()` reads it.
pub fn home_dir() -> Option<PathBuf> {
    let var = if cfg!(windows) { "USERPROFILE" } else { "HOME" };
    std::env::var_os(var).filter(|v| !v.is_empty()).map(PathBuf::from)
}

pub fn key_path(home: &Path, port: u16) -> PathBuf {
    home.join(".freefall").join(format!("brain-{port}.json"))
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

fn unhex(s: &str) -> Option<Vec<u8>> {
    if s.len() % 2 != 0 || !s.bytes().all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase()) {
        return None;
    }
    (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16).ok())
        .collect()
}

/// 64 lowercase hex digits: a nonce, a challenge or a proof.
pub fn valid_hex64(s: &str) -> bool {
    s.len() == 64 && unhex(s).is_some()
}

/// The key the brain on `port` wrote for this user.
pub fn read_key(path: &Path) -> Result<Key, String> {
    let text = std::fs::read_to_string(path).map_err(|e| {
        format!(
            "no brain key at {} ({e}): start the brain with `freefall serve` as this user",
            path.display()
        )
    })?;
    let value: serde_json::Value =
        serde_json::from_str(&text).map_err(|_| format!("the brain key file {} is not valid", path.display()))?;
    let key = value
        .get("key")
        .and_then(|k| k.as_str())
        .filter(|k| valid_hex64(k))
        .and_then(unhex)
        .ok_or_else(|| format!("the brain key file {} has no valid key", path.display()))?;
    key.try_into().map_err(|_| "bad key length".to_string())
}

pub fn new_nonce() -> Result<String, String> {
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| format!("no random numbers from the OS: {e}"))?;
    Ok(hex(&bytes))
}

fn mac(key: &Key, label: &[u8], value: &str) -> HmacSha256 {
    let mut m = HmacSha256::new_from_slice(key).expect("HMAC takes any key length");
    m.update(label);
    m.update(value.as_bytes());
    m
}

pub fn brain_proof(key: &Key, nonce: &str) -> String {
    hex(&mac(key, b"freefall-brain:", nonce).finalize().into_bytes())
}

pub fn client_proof(key: &Key, challenge: &str) -> String {
    hex(&mac(key, b"freefall-client:", challenge).finalize().into_bytes())
}

/// The brain's answer to our nonce, compared in constant time.
pub fn brain_proof_ok(key: &Key, nonce: &str, presented: &str) -> bool {
    match unhex(presented) {
        Some(bytes) => mac(key, b"freefall-brain:", nonce).verify_slice(&bytes).is_ok(),
        None => false,
    }
}

/// `text` with `client_proof` added to its data when it is session.create;
/// None for any other message.
pub fn with_client_proof(text: &str, proof: &str) -> Option<String> {
    let mut value: serde_json::Value = serde_json::from_str(text).ok()?;
    if value.get("type").and_then(|t| t.as_str()) != Some("session.create") {
        return None;
    }
    let data = value.get_mut("data")?.as_object_mut()?;
    data.insert(CLIENT_PROOF_FIELD.into(), serde_json::Value::String(proof.into()));
    serde_json::to_string(&value).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key() -> Key {
        let mut k = [0u8; 32];
        for (i, b) in k.iter_mut().enumerate() {
            *b = i as u8;
        }
        k
    }

    // The same vectors as the Python brain: bytes(range(32)), "ab" * 32.
    const NONCE: &str = "abababababababababababababababababababababababababababababababab";
    const BRAIN: &str = "6ea7a7254f0b3061719f2d9308e29ae81bc4d7eb77083f2d357358a75bb8923d";
    const CLIENT: &str = "f848b18a3c4f36f6ec7d4a304b50f8b3d55466adab626d8bfc764958c3e38b7f";

    #[test]
    fn proofs_match_the_python_brain() {
        assert_eq!(brain_proof(&key(), NONCE), BRAIN);
        assert_eq!(client_proof(&key(), NONCE), CLIENT);
    }

    #[test]
    fn brain_proof_check_is_exact() {
        assert!(brain_proof_ok(&key(), NONCE, BRAIN));
        assert!(!brain_proof_ok(&key(), NONCE, CLIENT));
        assert!(!brain_proof_ok(&key(), NONCE, &BRAIN.to_uppercase()));
        assert!(!brain_proof_ok(&key(), NONCE, "zz"));
        assert!(!brain_proof_ok(&[0u8; 32], NONCE, BRAIN));
    }

    #[test]
    fn nonces_are_fresh_hex() {
        let a = new_nonce().unwrap();
        let b = new_nonce().unwrap();
        assert!(valid_hex64(&a) && valid_hex64(&b) && a != b);
    }

    #[test]
    fn the_proof_goes_into_session_create_only() {
        let create = r#"{"type":"session.create","id":"c1","data":{"mode":"dry-run","modes":["dry-run"]}}"#;
        let out = with_client_proof(create, CLIENT).unwrap();
        let v: serde_json::Value = serde_json::from_str(&out).unwrap();
        assert_eq!(v["data"][CLIENT_PROOF_FIELD], CLIENT);
        assert_eq!(v["data"]["mode"], "dry-run");
        assert!(with_client_proof(r#"{"type":"input.text.append","data":{"text":"x"}}"#, CLIENT).is_none());
        assert!(with_client_proof("not json", CLIENT).is_none());
    }

    #[test]
    fn key_file_reads_like_the_brain_writes_it() {
        let dir = std::env::temp_dir().join(format!("ff-auth-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("brain-1.json");
        std::fs::write(
            &path,
            format!(r#"{{"version": 1, "pid": 1, "key": "{}"}}"#, hex(&key())),
        )
        .unwrap();
        assert_eq!(read_key(&path).unwrap(), key());
        std::fs::write(&path, r#"{"key": "zz"}"#).unwrap();
        assert!(read_key(&path).is_err());
        std::fs::remove_file(&path).unwrap();
        assert!(read_key(&path).unwrap_err().contains("freefall serve"));
        std::fs::remove_dir_all(&dir).ok();
    }
}
