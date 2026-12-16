//! The app's confirmation form on a real desktop. A window appears for a few
//! seconds, so these run only with FREEFALL_WINDOWS_UI=1; no keyboard or
//! mouse input is sent. FREEFALL_SAVE_FORMS=dir also saves what the form
//! looks like (its client area) as a JPEG.

#![cfg(windows)]

use std::cell::RefCell;
use std::rc::Rc;
use std::time::{Duration, Instant};

use freefall_windows::forms::{self, TIMED_OUT};
use freefall_windows::win::forms::{Action, is_dialog_message, is_open, open};
use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DIB_RGB_COLORS, DeleteDC,
    DeleteObject, GetDC, GetDIBits, HGDIOBJ, ReleaseDC, SRCCOPY, SelectObject,
};
use windows::Win32::UI::WindowsAndMessaging::{
    DM_GETDEFID, DispatchMessageW, GetClientRect, GetDlgItemTextW, MSG, PM_REMOVE, PeekMessageW, SendMessageW,
    TranslateMessage,
};

fn on_desktop() -> bool {
    if std::env::var("FREEFALL_WINDOWS_UI").as_deref() == Ok("1") {
        return true;
    }
    eprintln!("skipped: set FREEFALL_WINDOWS_UI=1 (a window appears for a few seconds)");
    false
}

/// Run this thread's messages for `limit`, or until `done`.
fn pump(limit: Duration, done: impl Fn() -> bool) {
    let end = Instant::now() + limit;
    let mut msg = MSG::default();
    while Instant::now() < end && !done() {
        // SAFETY: this thread's own message queue.
        unsafe {
            while PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE).as_bool() {
                if !is_dialog_message(&msg) {
                    let _ = TranslateMessage(&msg);
                    DispatchMessageW(&msg);
                }
            }
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

fn text(hwnd: HWND, id: u16) -> String {
    let mut buf = [0u16; 256];
    // SAFETY: a control of a live dialog of this thread.
    let n = unsafe { GetDlgItemTextW(hwnd, id as i32, &mut buf) } as usize;
    String::from_utf16_lossy(&buf[..n])
}

/// The form's client area as it is on screen (it is topmost), as a JPEG.
fn save(hwnd: HWND, name: &str) {
    let Some(dir) = std::env::var_os("FREEFALL_SAVE_FORMS") else {
        return;
    };
    // SAFETY: GDI objects made and freed here; the buffer is w*h*4 bytes.
    let img = unsafe {
        let mut r = Default::default();
        GetClientRect(hwnd, &mut r).unwrap();
        let (w, h) = (r.right - r.left, r.bottom - r.top);
        let src = GetDC(Some(hwnd));
        let dc = CreateCompatibleDC(Some(src));
        let bmp = CreateCompatibleBitmap(src, w, h);
        let old = SelectObject(dc, HGDIOBJ(bmp.0));
        BitBlt(dc, 0, 0, w, h, Some(src), 0, 0, SRCCOPY).unwrap();
        SelectObject(dc, old);
        let mut info = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut data = vec![0u8; (w * h * 4) as usize];
        GetDIBits(
            dc,
            bmp,
            0,
            h as u32,
            Some(data.as_mut_ptr() as *mut _),
            &mut info,
            DIB_RGB_COLORS,
        );
        let _ = DeleteObject(HGDIOBJ(bmp.0));
        let _ = DeleteDC(dc);
        ReleaseDC(Some(hwnd), src);
        for px in data.chunks_mut(4) {
            px[3] = 255;
        }
        freefall_windows::frame::Bgra {
            width: w as u32,
            height: h as u32,
            data,
        }
    };
    freefall_windows::win::init().unwrap();
    let jpeg = freefall_windows::win::jpeg::Jpeg::new().unwrap().encode(&img).unwrap();
    std::fs::write(std::path::Path::new(&dir).join(name), jpeg).unwrap();
}

#[test]
fn a_question_nobody_answers_is_a_no() {
    if !on_desktop() {
        return;
    }
    let pressed = Rc::new(RefCell::new(Vec::new()));
    let p = Rc::clone(&pressed);
    let hwnd = open(
        forms::confirm_form("press Return in Mail (send the message to Sam)", 2),
        Box::new(move |_, button, _| {
            p.borrow_mut().push(button);
            Action::Stay // a countdown closes the form whatever the handler says
        }),
    )
    .unwrap();
    pump(Duration::from_millis(400), || false);
    assert_eq!(text(hwnd, forms::CONFIRM_STATUS), "No answer in 2 s means no.");
    // SAFETY: asks a live dialog of this thread for its default button.
    let default = unsafe { SendMessageW(hwnd, DM_GETDEFID, Some(WPARAM(0)), Some(LPARAM(0))) };
    assert_eq!((default.0 & 0xFFFF) as u16, forms::DENY, "Enter is Don't allow");
    save(hwnd, "confirm.jpg");
    pump(Duration::from_secs(6), || !is_open(hwnd));
    assert!(!is_open(hwnd), "the form closed itself");
    assert_eq!(*pressed.borrow(), [TIMED_OUT], "answered once, as no");
}
