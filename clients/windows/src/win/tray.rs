//! The notification-area icon and its menu, on a hidden window that also
//! receives the session's notes (WM_NOTE) and finished background work
//! (WM_DONE) for the app.

use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::{
    BI_RGB, BITMAPINFO, BITMAPINFOHEADER, CreateBitmap, CreateDIBSection, DIB_RGB_COLORS, DeleteObject, HGDIOBJ,
};
use windows::Win32::UI::Shell::{
    NIF_ICON, NIF_MESSAGE, NIF_SHOWTIP, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_MODIFY, NIM_SETVERSION, NOTIFYICON_VERSION_4,
    NOTIFYICONDATAW, Shell_NotifyIconW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreateIconIndirect, CreatePopupMenu, DestroyIcon, DestroyMenu, GetCursorPos, GetSystemMetrics, HICON,
    HMENU, ICONINFO, MENU_ITEM_FLAGS, MF_CHECKED, MF_GRAYED, MF_POPUP, MF_SEPARATOR, MF_STRING, MFT_RADIOCHECK,
    PostMessageW, SM_CXSMICON, SetForegroundWindow, TPM_BOTTOMALIGN, TPM_RETURNCMD, TPM_RIGHTBUTTON, TrackPopupMenu,
    WM_APP, WM_NULL,
};
use windows::core::HSTRING;

use crate::app_menu::MenuItem;
use crate::overlay_model::icon_bgra;

/// Clicks on the icon (NOTIFYICON_VERSION_4: the event is LOWORD(lparam)).
pub const WM_TRAY: u32 = WM_APP + 1;
/// A note from the session is waiting in the app's channel.
pub const WM_NOTE: u32 = WM_APP + 2;
/// Background work finished (wparam: its id).
pub const WM_DONE: u32 = WM_APP + 3;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Look {
    Idle,
    Active,
    Offline,
}

pub struct Tray {
    hwnd: HWND,
    icons: [HICON; 3],
    look: Look,
    tip: String,
}

/// A premultiplied 32-bit icon from `icon_bgra`.
fn make_icon(size: i32, active: bool, connected: bool) -> Result<HICON, String> {
    let px = icon_bgra(size as u32, active, connected);
    let info = BITMAPINFO {
        bmiHeader: BITMAPINFOHEADER {
            biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: size,
            biHeight: -size, // top down
            biPlanes: 1,
            biBitCount: 32,
            biCompression: BI_RGB.0,
            ..Default::default()
        },
        ..Default::default()
    };
    // SAFETY: a DIB of exactly size*size*4 bytes, filled from `px`; both
    // bitmaps are deleted once the icon has copied them.
    unsafe {
        let mut bits = std::ptr::null_mut();
        let color = CreateDIBSection(None, &info, DIB_RGB_COLORS, &mut bits, None, 0).map_err(|e| e.to_string())?;
        std::ptr::copy_nonoverlapping(px.as_ptr(), bits as *mut u8, px.len());
        let mask = CreateBitmap(size, size, 1, 1, None);
        let icon = CreateIconIndirect(&ICONINFO {
            fIcon: true.into(),
            hbmMask: mask,
            hbmColor: color,
            ..Default::default()
        });
        let _ = DeleteObject(HGDIOBJ(color.0));
        let _ = DeleteObject(HGDIOBJ(mask.0));
        icon.map_err(|e| e.to_string())
    }
}

fn copy_tip(dst: &mut [u16; 128], tip: &str) {
    let w: Vec<u16> = tip.encode_utf16().take(127).collect();
    dst[..w.len()].copy_from_slice(&w);
    dst[w.len()] = 0;
}

impl Tray {
    pub fn new(hwnd: HWND) -> Result<Tray, String> {
        // SAFETY: a plain metric read.
        let size = unsafe { GetSystemMetrics(SM_CXSMICON) }.max(16);
        let icons = [
            make_icon(size, false, true)?,
            make_icon(size, true, true)?,
            make_icon(size, false, false)?,
        ];
        let mut t = Tray {
            hwnd,
            icons,
            look: Look::Offline,
            tip: "Freefall".into(),
        };
        t.add();
        Ok(t)
    }

    fn data(&self) -> NOTIFYICONDATAW {
        let mut d = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: 1,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
            uCallbackMessage: WM_TRAY,
            hIcon: self.icons[self.look as usize],
            ..Default::default()
        };
        copy_tip(&mut d.szTip, &self.tip);
        d
    }

    /// Add the icon (again, after Explorer restarted: TaskbarCreated).
    pub fn add(&mut self) {
        let mut d = self.data();
        // SAFETY: a fully initialised NOTIFYICONDATAW for this window.
        unsafe {
            let _ = Shell_NotifyIconW(NIM_ADD, &d);
            d.Anonymous.uVersion = NOTIFYICON_VERSION_4;
            let _ = Shell_NotifyIconW(NIM_SETVERSION, &d);
        }
    }

    pub fn set(&mut self, look: Look, tip: &str) {
        if look == self.look && tip == self.tip {
            return;
        }
        self.look = look;
        self.tip = tip.into();
        let d = self.data();
        // SAFETY: as in `add`.
        let _ = unsafe { Shell_NotifyIconW(NIM_MODIFY, &d) };
    }

    pub fn hwnd(&self) -> HWND {
        self.hwnd
    }
}

impl Drop for Tray {
    fn drop(&mut self) {
        let d = self.data();
        // SAFETY: removes this window's icon; the icons are ours.
        unsafe {
            let _ = Shell_NotifyIconW(NIM_DELETE, &d);
            for i in self.icons {
                let _ = DestroyIcon(i);
            }
        }
    }
}

fn build(menu: HMENU, items: &[MenuItem]) -> Result<(), String> {
    for i in items {
        // SAFETY: appending to a menu we created; strings outlive the calls.
        unsafe {
            match i {
                MenuItem::Separator => AppendMenuW(menu, MF_SEPARATOR, 0, None),
                MenuItem::Action {
                    id,
                    label,
                    enabled,
                    checked,
                    radio,
                } => {
                    let mut flags = MF_STRING;
                    if !enabled {
                        flags |= MF_GRAYED;
                    }
                    if *checked {
                        flags |= MF_CHECKED;
                    }
                    if *radio {
                        flags |= MENU_ITEM_FLAGS(MFT_RADIOCHECK.0);
                    }
                    AppendMenuW(menu, flags, *id as usize, &HSTRING::from(label.as_str()))
                }
                MenuItem::Sub { label, items } => {
                    let sub = CreatePopupMenu().map_err(|e| e.to_string())?;
                    build(sub, items)?;
                    AppendMenuW(menu, MF_POPUP, sub.0 as usize, &HSTRING::from(label.as_str()))
                }
            }
            .map_err(|e| e.to_string())?;
        }
    }
    Ok(())
}

/// Show `items` at the pointer; the chosen command id, if any.
pub fn show_menu(hwnd: HWND, items: &[MenuItem]) -> Option<u32> {
    // SAFETY: a popup menu owned here and destroyed (with its submenus)
    // before returning; the window is ours.
    unsafe {
        let menu = CreatePopupMenu().ok()?;
        if build(menu, items).is_err() {
            let _ = DestroyMenu(menu);
            return None;
        }
        let mut pt = POINT::default();
        let _ = GetCursorPos(&mut pt);
        // Without this the menu does not close when the user clicks elsewhere.
        let _ = SetForegroundWindow(hwnd);
        let chosen = TrackPopupMenu(
            menu,
            TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_BOTTOMALIGN,
            pt.x,
            pt.y,
            None,
            hwnd,
            None,
        );
        let _ = PostMessageW(Some(hwnd), WM_NULL, WPARAM(0), LPARAM(0));
        let _ = DestroyMenu(menu);
        (chosen.0 != 0).then_some(chosen.0 as u32)
    }
}
