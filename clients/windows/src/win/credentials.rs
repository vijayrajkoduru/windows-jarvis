//! API keys in Windows Credential Manager (generic credentials of the user
//! signed in, kept on this PC, never roaming). The brain reads keys only from
//! its environment, so the app reads them here and hands them to the brain it
//! starts; nothing is written to a file.

use windows::Win32::Foundation::ERROR_NOT_FOUND;
use windows::Win32::Security::Credentials::{
    CRED_FLAGS, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC, CREDENTIALW, CredDeleteW, CredFree, CredReadW,
    CredWriteW,
};
use windows::core::{HSTRING, PWSTR};

use crate::secrets;

/// Store a key for the brain variable `env` (replacing one stored before).
/// Credential Manager shows it under Windows Credentials > Generic as
/// "Freefall:OPENAI_API_KEY".
pub fn save(env: &str, value: &str) -> Result<(), String> {
    secrets::check_env_name(env)?;
    let value = secrets::check_value(value)?;
    write(&secrets::target_name(env), env, value).map_err(|e| format!("Credential Manager: could not save {env}: {e}"))
}

/// The stored key for `env`, if there is one.
pub fn load(env: &str) -> Result<Option<String>, String> {
    secrets::check_env_name(env)?;
    let bytes =
        read(&secrets::target_name(env)).map_err(|e| format!("Credential Manager: could not read {env}: {e}"))?;
    // Written by `save` as UTF-8; anything else was not written by Freefall.
    Ok(bytes
        .and_then(|b| String::from_utf8(b).ok())
        .filter(|v| secrets::check_value(v).is_ok()))
}

/// Remove the stored key for `env`. Removing one that is not there is fine.
pub fn delete(env: &str) -> Result<(), String> {
    secrets::check_env_name(env)?;
    remove(&secrets::target_name(env)).map_err(|e| format!("Credential Manager: could not remove {env}: {e}"))
}

/// Every stored key, as (variable, value), for the brain's environment.
pub fn load_all() -> Result<Vec<(&'static str, String)>, String> {
    let mut out = Vec::new();
    for env in secrets::KEY_ENVS.iter().map(|k| k.env) {
        if let Some(v) = load(env)? {
            out.push((env, v));
        }
    }
    Ok(out)
}

fn write(target: &str, user: &str, value: &str) -> windows::core::Result<()> {
    let target = HSTRING::from(target);
    let user = HSTRING::from(user);
    let blob = value.as_bytes();
    let cred = CREDENTIALW {
        Flags: CRED_FLAGS(0),
        Type: CRED_TYPE_GENERIC,
        TargetName: PWSTR(target.as_ptr() as *mut _),
        CredentialBlobSize: blob.len() as u32,
        CredentialBlob: blob.as_ptr() as *mut _,
        Persist: CRED_PERSIST_LOCAL_MACHINE,
        UserName: PWSTR(user.as_ptr() as *mut _),
        ..Default::default()
    };
    // SAFETY: every pointer in `cred` outlives the call, which copies them.
    unsafe { CredWriteW(&cred, 0) }
}

fn read(target: &str) -> windows::core::Result<Option<Vec<u8>>> {
    let target = HSTRING::from(target);
    let mut cred: *mut CREDENTIALW = std::ptr::null_mut();
    // SAFETY: CredReadW allocates `cred`; it is copied out, then freed.
    unsafe {
        match CredReadW(&target, CRED_TYPE_GENERIC, None, &mut cred) {
            Ok(()) => {}
            Err(e) if e.code() == ERROR_NOT_FOUND.to_hresult() => return Ok(None),
            Err(e) => return Err(e),
        }
        let c = &*cred;
        let bytes = if c.CredentialBlob.is_null() {
            Vec::new()
        } else {
            std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize).to_vec()
        };
        CredFree(cred as *const _);
        Ok(Some(bytes))
    }
}

fn remove(target: &str) -> windows::core::Result<()> {
    let target = HSTRING::from(target);
    // SAFETY: a plain call with a live string.
    match unsafe { CredDeleteW(&target, CRED_TYPE_GENERIC, None) } {
        Err(e) if e.code() == ERROR_NOT_FOUND.to_hresult() => Ok(()),
        other => other,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A throwaway entry of its own, never one of the user's keys.
    #[test]
    fn a_key_round_trips_through_credential_manager() {
        let target = format!("Freefall-test:{}", std::process::id());
        assert_eq!(read(&target).unwrap(), None);
        write(&target, "TEST", "sk-test-1234567890").unwrap();
        assert_eq!(read(&target).unwrap().as_deref(), Some(&b"sk-test-1234567890"[..]));
        write(&target, "TEST", "sk-replaced").unwrap();
        assert_eq!(read(&target).unwrap().as_deref(), Some(&b"sk-replaced"[..]));
        remove(&target).unwrap();
        assert_eq!(read(&target).unwrap(), None);
        remove(&target).unwrap();
    }

    #[test]
    fn only_the_brains_key_names_reach_credential_manager() {
        assert!(save("PATH", "C:\\evil").is_err());
        assert!(load("PYTHONPATH").is_err());
        assert!(delete("FREEFALL_OWNER_TOKEN").is_err());
        assert!(
            save("OPENAI_API_KEY", "two words").is_err(),
            "refused before anything is written"
        );
    }
}
