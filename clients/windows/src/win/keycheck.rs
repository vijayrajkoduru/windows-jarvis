//! One HTTPS GET through WinHTTP (built into Windows, the system proxy
//! honoured), for the key check: only the status code is read.

use windows::Win32::Networking::WinHttp::{
    WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, WINHTTP_FLAG_SECURE, WINHTTP_OPEN_REQUEST_FLAGS, WINHTTP_QUERY_FLAG_NUMBER,
    WINHTTP_QUERY_STATUS_CODE, WinHttpCloseHandle, WinHttpConnect, WinHttpOpen, WinHttpOpenRequest,
    WinHttpQueryHeaders, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetTimeouts,
};
use windows::core::{HSTRING, PCWSTR};

use crate::key_check::{self, Plan, Verdict};

/// Closes a WinHTTP handle when dropped.
struct Handle(*mut core::ffi::c_void);

impl Drop for Handle {
    fn drop(&mut self) {
        if !self.0.is_null() {
            // SAFETY: a handle WinHTTP returned, closed once.
            let _ = unsafe { WinHttpCloseHandle(self.0) };
        }
    }
}

fn open(h: *mut core::ffi::c_void) -> Option<Handle> {
    (!h.is_null()).then_some(Handle(h))
}

/// scheme, host, port, path-and-query.
fn split(url: &str) -> Option<(bool, String, u16, String)> {
    let (scheme, rest) = url.split_once("://")?;
    let secure = match scheme.to_ascii_lowercase().as_str() {
        "https" => true,
        "http" => false,
        _ => return None,
    };
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    let (host, port) = match authority.rsplit_once(':') {
        Some((h, p)) if !h.ends_with(']') || authority.starts_with('[') => (h, p.parse().ok()?),
        _ => (authority, if secure { 443 } else { 80 }),
    };
    Some((
        secure,
        host.trim_matches(['[', ']']).to_string(),
        port,
        path.to_string(),
    ))
}

/// The status code of a GET, or None when nothing answered within 10 s.
pub fn get_status(url: &str, headers: &[(String, String)]) -> Option<u16> {
    let (secure, host, port, path) = split(url)?;
    let header_text: String = headers.iter().map(|(k, v)| format!("{k}: {v}\r\n")).collect();
    let header_wide: Vec<u16> = header_text.encode_utf16().collect();
    // SAFETY: plain WinHTTP calls; every handle is closed by `Handle`, and
    // every string outlives the call that reads it.
    unsafe {
        let session = open(WinHttpOpen(
            &HSTRING::from("Freefall"),
            WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
            PCWSTR::null(),
            PCWSTR::null(),
            0,
        ))?;
        WinHttpSetTimeouts(session.0, 10_000, 10_000, 10_000, 10_000).ok()?;
        let conn = open(WinHttpConnect(session.0, &HSTRING::from(host), port, 0))?;
        let flags = if secure {
            WINHTTP_FLAG_SECURE
        } else {
            WINHTTP_OPEN_REQUEST_FLAGS(0)
        };
        let req = open(WinHttpOpenRequest(
            conn.0,
            &HSTRING::from("GET"),
            &HSTRING::from(path),
            PCWSTR::null(),
            PCWSTR::null(),
            std::ptr::null(),
            flags,
        ))?;
        let hdrs = (!header_wide.is_empty()).then_some(&header_wide[..]);
        WinHttpSendRequest(req.0, hdrs, None, 0, 0, 0).ok()?;
        WinHttpReceiveResponse(req.0, std::ptr::null_mut()).ok()?;
        let mut status = 0u32;
        let mut size = std::mem::size_of::<u32>() as u32;
        WinHttpQueryHeaders(
            req.0,
            WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some(&mut status as *mut u32 as *mut _),
            &mut size,
            std::ptr::null_mut(),
        )
        .ok()?;
        u16::try_from(status).ok()
    }
}

/// Check `key` for `vendor`; None when there is nothing to check.
pub fn check(vendor: &str, key: &str) -> Option<Verdict> {
    let env = format!("FREEFALL_{}_BASE_URL", vendor.to_ascii_uppercase().replace('-', "_"));
    let base = std::env::var(env).ok();
    match key_check::plan(vendor, key, base.as_deref()) {
        Plan::Send { url, headers, custom } => Some(key_check::verdict(get_status(&url, &headers), custom)),
        Plan::SaveUnchecked => Some(Verdict::NotVerified),
        Plan::Nothing => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn urls_split_into_what_winhttp_takes() {
        assert_eq!(
            split("https://api.openai.com/v1/models"),
            Some((true, "api.openai.com".into(), 443, "/v1/models".into()))
        );
        assert_eq!(
            split("http://127.0.0.1:4000/v1/models?x=1"),
            Some((false, "127.0.0.1".into(), 4000, "/v1/models?x=1".into()))
        );
        assert_eq!(
            split("http://[::1]:8000/m"),
            Some((false, "::1".into(), 8000, "/m".into()))
        );
        assert_eq!(split("https://h"), Some((true, "h".into(), 443, "/".into())));
        assert_eq!(split("ftp://h/x"), None);
    }

    #[test]
    fn a_local_server_answers_with_its_status() {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let server = std::thread::spawn(move || {
            let (mut s, _) = listener.accept().unwrap();
            let mut buf = [0u8; 2048];
            let n = s.read(&mut buf).unwrap();
            let req = String::from_utf8_lossy(&buf[..n]).to_string();
            s.write_all(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                .unwrap();
            req
        });
        let headers = [("Authorization".to_string(), "Bearer sk-test".to_string())];
        let status = get_status(&format!("http://127.0.0.1:{port}/v1/models"), &headers);
        let req = server.join().unwrap();
        assert_eq!(status, Some(401));
        assert!(req.starts_with("GET /v1/models HTTP/1.1"), "{req}");
        assert!(req.contains("Authorization: Bearer sk-test"), "{req}");
    }
}
