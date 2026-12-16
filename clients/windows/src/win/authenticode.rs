//! Who signed a file, as Windows checks it (WinVerifyTrust, the Authenticode
//! policy Explorer and Get-AuthenticodeSignature use), with the whole chain
//! checked for revocation. The signer's name is the certificate's simple
//! display name, the "Signer" Get-AuthenticodeSignature shows.

use std::path::Path;

use windows::Win32::Foundation::{HANDLE, HWND, INVALID_HANDLE_VALUE};
use windows::Win32::Security::Cryptography::{CERT_NAME_SIMPLE_DISPLAY_TYPE, CertGetNameStringW};
use windows::Win32::Security::WinTrust::{
    WINTRUST_ACTION_GENERIC_VERIFY_V2, WINTRUST_DATA, WINTRUST_DATA_0, WINTRUST_FILE_INFO, WTD_CHOICE_FILE,
    WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT, WTD_REVOKE_WHOLECHAIN, WTD_STATEACTION_CLOSE, WTD_STATEACTION_VERIFY,
    WTD_UI_NONE, WTHelperGetProvSignerFromChain, WTHelperProvDataFromStateData, WinVerifyTrust,
};
use windows::core::{HSTRING, PCWSTR};

use crate::app_update::Signature;

/// TRUST_E_NOSIGNATURE.
const NO_SIGNATURE: u32 = 0x800B_0100;
/// TRUST_E_SUBJECT_FORM_UNKNOWN: no signature can be read from this kind of file.
const UNKNOWN_FORM: u32 = 0x800B_0003;

pub fn signature(path: &Path) -> Signature {
    let wide = HSTRING::from(path.as_os_str());
    let mut file = WINTRUST_FILE_INFO {
        cbStruct: size_of::<WINTRUST_FILE_INFO>() as u32,
        pcwszFilePath: PCWSTR(wide.as_ptr()),
        hFile: HANDLE::default(),
        pgKnownSubject: std::ptr::null_mut(),
    };
    let mut data = WINTRUST_DATA {
        cbStruct: size_of::<WINTRUST_DATA>() as u32,
        dwUIChoice: WTD_UI_NONE,
        fdwRevocationChecks: WTD_REVOKE_WHOLECHAIN,
        dwUnionChoice: WTD_CHOICE_FILE,
        Anonymous: WINTRUST_DATA_0 { pFile: &mut file },
        dwStateAction: WTD_STATEACTION_VERIFY,
        dwProvFlags: WTD_REVOCATION_CHECK_CHAIN_EXCLUDE_ROOT,
        ..Default::default()
    };
    let mut action = WINTRUST_ACTION_GENERIC_VERIFY_V2;
    // SAFETY: `data` points at `file`, which points at `wide`; all three
    // outlive both calls. No window: WTD_UI_NONE.
    let status =
        unsafe { WinVerifyTrust(HWND(INVALID_HANDLE_VALUE.0), &mut action, &mut data as *mut _ as *mut _) } as u32;
    let out = if status == 0 {
        // SAFETY: the state data of a successful verify, read before it is closed.
        match unsafe { signer_name(data.hWVTStateData) } {
            Some(name) => Signature::Signed(name),
            None => Signature::Invalid("no signer certificate".into()),
        }
    } else if status == NO_SIGNATURE || status == UNKNOWN_FORM {
        Signature::Unsigned
    } else {
        Signature::Invalid(format!("0x{status:08X}"))
    };
    data.dwStateAction = WTD_STATEACTION_CLOSE;
    // SAFETY: frees the state the verify call kept.
    unsafe {
        WinVerifyTrust(HWND(INVALID_HANDLE_VALUE.0), &mut action, &mut data as *mut _ as *mut _);
    }
    out
}

/// The leaf certificate's simple display name.
///
/// # Safety
/// `state` is the hWVTStateData of a successful WinVerifyTrust, not yet closed.
unsafe fn signer_name(state: HANDLE) -> Option<String> {
    // SAFETY: per the contract above; each pointer is checked before use and
    // is owned by the trust state, which outlives this function.
    unsafe {
        let prov = WTHelperProvDataFromStateData(state);
        if prov.is_null() {
            return None;
        }
        let sgnr = WTHelperGetProvSignerFromChain(prov, 0, false, 0);
        if sgnr.is_null() || (*sgnr).csCertChain == 0 || (*sgnr).pasCertChain.is_null() {
            return None;
        }
        let cert = (*(*sgnr).pasCertChain).pCert;
        if cert.is_null() {
            return None;
        }
        let mut buf = [0u16; 512];
        let n = CertGetNameStringW(cert, CERT_NAME_SIMPLE_DISPLAY_TYPE, 0, None, Some(&mut buf)) as usize;
        // n counts the terminating NUL; 1 is an empty name.
        (n > 1).then(|| String::from_utf16_lossy(&buf[..n - 1]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signed_programs_name_their_signer_and_a_test_build_is_unsigned() {
        // Most of Windows is signed through catalogs, which a file check does
        // not read; these carry their own signature where they are present.
        let system = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
        let signed: Vec<String> = ["MRT.exe", "MpSigStub.exe"]
            .iter()
            .map(|n| Path::new(&system).join("System32").join(n))
            .filter(|p| p.exists())
            .map(|p| match signature(&p) {
                Signature::Signed(name) => name,
                other => panic!("{}: {other:?}", p.display()),
            })
            .collect();
        assert!(signed.iter().all(|n| n.starts_with("Microsoft ")), "{signed:?}");
        if signed.is_empty() {
            eprintln!("no program with its own signature here: only the unsigned cases ran");
        }
        let me = std::env::current_exe().unwrap();
        assert_eq!(signature(&me), Signature::Unsigned);
        let text = std::env::temp_dir().join(format!("freefall-sig-{}.txt", std::process::id()));
        std::fs::write(&text, "not a program").unwrap();
        assert_eq!(signature(&text), Signature::Unsigned);
        let _ = std::fs::remove_file(text);
        let gone = std::env::temp_dir().join("freefall-no-such-file.msi");
        assert!(matches!(signature(&gone), Signature::Invalid(_)));
    }
}
