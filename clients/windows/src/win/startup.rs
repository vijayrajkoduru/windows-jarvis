//! Start Freefall when the user signs in: a value in the user's own Run key
//! (HKCU, no administrator rights), as Task Manager's Startup apps lists it.

use std::path::Path;

use windows::Win32::Foundation::{ERROR_FILE_NOT_FOUND, WIN32_ERROR};
use windows::Win32::System::Registry::{
    HKEY_CURRENT_USER, REG_SZ, RRF_RT_REG_SZ, RegDeleteKeyValueW, RegGetValueW, RegSetKeyValueW,
};
use windows::core::{HSTRING, PCWSTR, w};

const RUN: PCWSTR = w!("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
const NAME: PCWSTR = w!("Freefall");

/// What Windows runs at sign-in.
pub fn command(exe: &Path) -> String {
    format!("\"{}\" --at-sign-in", exe.display())
}

pub fn enabled() -> bool {
    // SAFETY: a size query of one value; no buffer is written.
    let r = unsafe { RegGetValueW(HKEY_CURRENT_USER, RUN, NAME, RRF_RT_REG_SZ, None, None, None) };
    r.is_ok()
}

fn check(r: WIN32_ERROR, what: &str) -> Result<(), String> {
    r.ok().map_err(|e| format!("could not {what} the sign-in entry: {e}"))
}

pub fn set(on: bool) -> Result<(), String> {
    if !on {
        // SAFETY: removes our own value; a missing one is fine.
        let r = unsafe { RegDeleteKeyValueW(HKEY_CURRENT_USER, RUN, NAME) };
        return if r == ERROR_FILE_NOT_FOUND {
            Ok(())
        } else {
            check(r, "remove")
        };
    }
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    let value = HSTRING::from(command(&exe));
    let bytes = (value.len() + 1) * 2; // with the terminating NUL
    // SAFETY: a NUL-terminated UTF-16 string of `bytes` bytes, alive through the call.
    let r = unsafe {
        RegSetKeyValueW(
            HKEY_CURRENT_USER,
            RUN,
            NAME,
            REG_SZ.0,
            Some(value.as_ptr() as *const _),
            bytes as u32,
        )
    };
    check(r, "write")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_sign_in_command_quotes_the_path() {
        assert_eq!(
            command(Path::new(r"C:\Program Files\Freefall\freefall-app.exe")),
            r#""C:\Program Files\Freefall\freefall-app.exe" --at-sign-in"#
        );
    }
}
