//! The on-screen pill (what Freefall is doing) and the bubble with its
//! replies, bottom center of the screen under the pointer. One layered
//! window: click-through, never takes focus, always on top, and left out of
//! every screen capture (WDA_EXCLUDEFROMCAPTURE), so the brain never sees it
//! and it never covers what the brain looks at.

use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM};
use windows::Win32::Graphics::Gdi::{
    AC_SRC_ALPHA, AC_SRC_OVER, ANTIALIASED_QUALITY, BI_RGB, BITMAPINFO, BITMAPINFOHEADER, BLENDFUNCTION,
    CLIP_DEFAULT_PRECIS, CreateCompatibleDC, CreateDIBSection, CreateFontW, DEFAULT_CHARSET, DIB_RGB_COLORS,
    DT_CALCRECT, DT_LEFT, DT_NOPREFIX, DT_SINGLELINE, DT_VCENTER, DT_WORDBREAK, DeleteDC, DeleteObject, DrawTextW,
    FF_DONTCARE, FW_NORMAL, FW_SEMIBOLD, GetDC, GetMonitorInfoW, HDC, HFONT, HGDIOBJ, MONITOR_DEFAULTTONEAREST,
    MONITORINFO, MonitorFromPoint, OUT_DEFAULT_PRECIS, ReleaseDC, SelectObject, SetBkMode, SetTextColor, TRANSPARENT,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI};
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, GetCursorPos, RegisterClassW, SW_HIDE, SW_SHOWNOACTIVATE,
    SetWindowDisplayAffinity, ShowWindow, ULW_ALPHA, UpdateLayeredWindow, WDA_EXCLUDEFROMCAPTURE, WINDOW_EX_STYLE,
    WNDCLASSW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_POPUP,
};
use windows::core::{PCWSTR, w};

use crate::overlay_model::{Pill, round_rect_alpha};

const CLASS: PCWSTR = w!("FreefallOverlay");
/// The pill's and the bubble's background, 0xRRGGBB, and how opaque.
const BACKGROUND: u32 = 0x1C1C1F;
const OPACITY: u32 = 238;
const TEXT: u32 = 0xEDEDEF;

pub struct OverlayWindow {
    hwnd: HWND,
}

fn rgb(c: u32) -> COLORREF {
    // COLORREF is 0x00BBGGRR.
    COLORREF(((c & 0xFF) << 16) | (c & 0xFF00) | ((c >> 16) & 0xFF))
}

fn font(px: i32, weight: u32) -> HFONT {
    // SAFETY: a font object owned by the caller, deleted after drawing.
    unsafe {
        CreateFontW(
            -px,
            0,
            0,
            0,
            weight as i32,
            0,
            0,
            0,
            DEFAULT_CHARSET,
            OUT_DEFAULT_PRECIS,
            CLIP_DEFAULT_PRECIS,
            // Grey anti-aliasing: ClearType's colour fringes need an opaque background.
            ANTIALIASED_QUALITY,
            FF_DONTCARE.0 as u32,
            w!("Segoe UI"),
        )
    }
}

/// Lay out (or, with `draw`, draw) `text` in `font` within `rect`.
fn text(dc: HDC, f: HFONT, s: &str, rect: &mut RECT, flags: u32) {
    let mut w: Vec<u16> = s.encode_utf16().collect();
    // SAFETY: a DC and font of ours; the buffer outlives the call.
    unsafe {
        let old = SelectObject(dc, HGDIOBJ(f.0));
        DrawTextW(
            dc,
            &mut w,
            rect,
            windows::Win32::Graphics::Gdi::DRAW_TEXT_FORMAT(flags | DT_NOPREFIX.0),
        );
        SelectObject(dc, old);
    }
}

/// Where everything goes, in physical pixels.
#[derive(Clone, Copy)]
struct Layout {
    scale: f32,
    width: i32,
    height: i32,
    bubble: Option<RECT>,
    bubble_text: RECT,
    pill: Option<RECT>,
    pill_text: RECT,
    dot: (i32, i32, i32),
}

fn px(v: f32, scale: f32) -> i32 {
    (v * scale).round() as i32
}

unsafe extern "system" fn overlay_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    // SAFETY: the default handling for our own window.
    unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
}

impl OverlayWindow {
    pub fn new() -> Result<OverlayWindow, String> {
        // SAFETY: a window class and window of this process, on the UI thread.
        unsafe {
            let module = GetModuleHandleW(None).map_err(|e| e.to_string())?;
            let wc = WNDCLASSW {
                lpfnWndProc: Some(overlay_proc),
                hInstance: module.into(),
                lpszClassName: CLASS,
                ..Default::default()
            };
            // Fails harmlessly when already registered.
            RegisterClassW(&wc);
            let ex = WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE;
            let hwnd = CreateWindowExW(
                WINDOW_EX_STYLE(ex.0),
                CLASS,
                w!("Freefall"),
                WS_POPUP,
                0,
                0,
                1,
                1,
                None,
                None,
                Some(module.into()),
                None,
            )
            .map_err(|e| format!("overlay window: {e}"))?;
            // Windows 10 2004 and later; on older builds it fails and the
            // overlay could appear in what is shared, so it stays hidden.
            if SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE).is_err() {
                let _ = DestroyWindow(hwnd);
                return Err("this Windows cannot keep the overlay out of screen captures".into());
            }
            Ok(OverlayWindow { hwnd })
        }
    }

    pub fn hide(&self) {
        // SAFETY: our window.
        let _ = unsafe { ShowWindow(self.hwnd, SW_HIDE) };
    }

    /// Show `pill` and `bubble` (either may be absent; both absent hides).
    pub fn show(&self, pill: Option<&Pill>, bubble: Option<&str>) {
        if pill.is_none() && bubble.is_none() {
            self.hide();
            return;
        }
        if let Err(e) = self.paint(pill, bubble) {
            eprintln!("freefall: overlay: {e}");
            self.hide();
        }
    }

    fn paint(&self, pill: Option<&Pill>, bubble: Option<&str>) -> Result<(), String> {
        // SAFETY: GDI objects created here and deleted before returning; the
        // DIB's pixels are written only within its size.
        unsafe {
            let mut cursor = POINT::default();
            let _ = GetCursorPos(&mut cursor);
            let monitor = MonitorFromPoint(cursor, MONITOR_DEFAULTTONEAREST);
            let mut info = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            let _ = GetMonitorInfoW(monitor, &mut info);
            let (mut dx, mut dy) = (96u32, 96u32);
            let _ = GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dx, &mut dy);
            let scale = dx as f32 / 96.0;
            render(scale, pill, bubble, |dc, l, _| {
                let blend = BLENDFUNCTION {
                    BlendOp: AC_SRC_OVER as u8,
                    BlendFlags: 0,
                    SourceConstantAlpha: 255,
                    AlphaFormat: AC_SRC_ALPHA as u8,
                };
                let work = info.rcWork;
                let gap = px(28.0, scale);
                let at = POINT {
                    x: work.left + (work.right - work.left - l.width) / 2,
                    y: work.bottom - l.height - gap,
                };
                let size = SIZE {
                    cx: l.width,
                    cy: l.height,
                };
                let src = POINT::default();
                UpdateLayeredWindow(
                    self.hwnd,
                    None,
                    Some(&at),
                    Some(&size),
                    Some(dc),
                    Some(&src),
                    COLORREF(0),
                    Some(&blend),
                    ULW_ALPHA,
                )
                .map_err(|e| e.to_string())
            })??;
            let _ = ShowWindow(self.hwnd, SW_SHOWNOACTIVATE);
            Ok(())
        }
    }
}

/// Draw the pill and bubble at `scale` into a premultiplied 32-bit bitmap
/// selected into a memory DC, and hand both to `f`.
fn render<R>(
    scale: f32,
    pill: Option<&Pill>,
    bubble: Option<&str>,
    f: impl FnOnce(HDC, &Layout, &[u32]) -> R,
) -> Result<R, String> {
    // SAFETY: GDI objects created here and deleted before returning; the
    // DIB's pixels are written only within its size.
    unsafe {
        {
            let screen = GetDC(None);
            let dc = CreateCompatibleDC(Some(screen));
            ReleaseDC(None, screen);
            let pill_font = font(px(13.0, scale), FW_SEMIBOLD.0);
            let bubble_font = font(px(14.0, scale), FW_NORMAL.0);
            let l = layout(dc, scale, pill, bubble, pill_font, bubble_font);

            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: l.width,
                    biHeight: -l.height,
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: BI_RGB.0,
                    ..Default::default()
                },
                ..Default::default()
            };
            let mut bits = std::ptr::null_mut();
            let result = match CreateDIBSection(Some(dc), &bmi, DIB_RGB_COLORS, &mut bits, None, 0) {
                Ok(dib) => {
                    let old = SelectObject(dc, HGDIOBJ(dib.0));
                    let pixels = std::slice::from_raw_parts_mut(bits as *mut u32, (l.width * l.height) as usize);
                    // Opaque background colour everywhere first: GDI's grey text then
                    // blends with it, and the shapes' alpha is applied afterwards.
                    let bg = BACKGROUND;
                    pixels.fill(bg);
                    SetBkMode(dc, TRANSPARENT);
                    SetTextColor(dc, rgb(TEXT));
                    if let (Some(text_s), Some(_)) = (bubble, l.bubble) {
                        let mut r = l.bubble_text;
                        text(dc, bubble_font, text_s, &mut r, DT_LEFT.0 | DT_WORDBREAK.0);
                    }
                    if let (Some(p), Some(_)) = (pill, l.pill) {
                        let mut r = l.pill_text;
                        text(
                            dc,
                            pill_font,
                            &p.text,
                            &mut r,
                            DT_LEFT.0 | DT_SINGLELINE.0 | DT_VCENTER.0,
                        );
                    }
                    shape(pixels, &l, pill.map(|p| p.dot));
                    let r = f(dc, &l, pixels);
                    SelectObject(dc, old);
                    let _ = DeleteObject(HGDIOBJ(dib.0));
                    Ok(r)
                }
                Err(e) => Err(e.to_string()),
            };
            let _ = DeleteObject(HGDIOBJ(pill_font.0));
            let _ = DeleteObject(HGDIOBJ(bubble_font.0));
            let _ = DeleteDC(dc);
            result
        }
    }
}

impl Drop for OverlayWindow {
    fn drop(&mut self) {
        // SAFETY: our window, on the thread that made it.
        let _ = unsafe { DestroyWindow(self.hwnd) };
    }
}

fn layout(dc: HDC, scale: f32, pill: Option<&Pill>, bubble: Option<&str>, pf: HFONT, bf: HFONT) -> Layout {
    let pad = px(14.0, scale);
    let dot_d = px(8.0, scale);
    let dot_gap = px(8.0, scale);
    let pill_h = px(32.0, scale);
    let between = px(8.0, scale);
    let bubble_max = px(420.0, scale);

    let mut pill_w = 0;
    let mut pill_text = RECT::default();
    if let Some(p) = pill {
        let mut r = RECT {
            right: px(600.0, scale),
            ..Default::default()
        };
        text(dc, pf, &p.text, &mut r, DT_CALCRECT.0 | DT_SINGLELINE.0);
        pill_w = pad + dot_d + dot_gap + (r.right - r.left) + pad;
        pill_text = RECT {
            left: pad + dot_d + dot_gap,
            top: 0,
            right: pill_w - pad,
            bottom: pill_h,
        };
    }
    let mut bubble_w = 0;
    let mut bubble_h = 0;
    let mut bubble_text = RECT::default();
    if let Some(b) = bubble {
        let mut r = RECT {
            right: bubble_max - 2 * pad,
            ..Default::default()
        };
        text(dc, bf, b, &mut r, DT_CALCRECT.0 | DT_WORDBREAK.0);
        let tw = (r.right - r.left).min(bubble_max - 2 * pad);
        // At most 8 lines: a long reply is read aloud or shown in the log.
        let th = (r.bottom - r.top).min(px(8.0 * 19.0, scale));
        bubble_w = tw + 2 * pad;
        bubble_h = th + px(20.0, scale);
        bubble_text = RECT {
            left: pad,
            top: px(10.0, scale),
            right: pad + tw,
            bottom: px(10.0, scale) + th,
        };
    }
    let width = pill_w.max(bubble_w).max(1);
    let height = (bubble_h
        + if pill.is_some() && bubble.is_some() { between } else { 0 }
        + if pill.is_some() { pill_h } else { 0 })
    .max(1);
    let bubble_rect = bubble.map(|_| {
        let left = (width - bubble_w) / 2;
        RECT {
            left,
            top: 0,
            right: left + bubble_w,
            bottom: bubble_h,
        }
    });
    let pill_rect = pill.map(|_| {
        let left = (width - pill_w) / 2;
        RECT {
            left,
            top: height - pill_h,
            right: left + pill_w,
            bottom: height,
        }
    });
    let shift = |mut r: RECT, by: &Option<RECT>| {
        if let Some(b) = by {
            r.left += b.left;
            r.right += b.left;
            r.top += b.top;
            r.bottom += b.top;
        }
        r
    };
    Layout {
        scale,
        width,
        height,
        bubble_text: shift(bubble_text, &bubble_rect),
        pill_text: shift(pill_text, &pill_rect),
        dot: pill_rect.map_or((0, 0, 0), |p| (p.left + pad + dot_d / 2, p.top + pill_h / 2, dot_d / 2)),
        bubble: bubble_rect,
        pill: pill_rect,
    }
}

/// Cut the shapes out of the painted rectangle and premultiply: rounded
/// bubble and pill at OPACITY, the dot in its colour, nothing elsewhere.
fn shape(pixels: &mut [u32], l: &Layout, dot: Option<u32>) {
    let w = l.width as usize;
    let inside = |r: &Option<RECT>, x: i32, y: i32, radius: f32| -> u32 {
        match r {
            Some(r) if x >= r.left && x < r.right && y >= r.top && y < r.bottom => round_rect_alpha(
                (x - r.left) as u32,
                (y - r.top) as u32,
                (r.right - r.left) as u32,
                (r.bottom - r.top) as u32,
                radius,
            ) as u32,
            _ => 0,
        }
    };
    let pill_r = l.pill.map_or(0.0, |p| (p.bottom - p.top) as f32 / 2.0);
    let bubble_r = 12.0 * l.scale;
    let (dcx, dcy, dr) = l.dot;
    for y in 0..l.height {
        for x in 0..l.width {
            let i = y as usize * w + x as usize;
            let mut a = inside(&l.bubble, x, y, bubble_r).max(inside(&l.pill, x, y, pill_r));
            let mut c = pixels[i] & 0x00FF_FFFF;
            if let Some(col) = dot {
                // 4x4 samples for a smooth dot.
                let mut hits = 0;
                for sy in 0..4 {
                    for sx in 0..4 {
                        let fx = x as f32 + (sx as f32 + 0.5) / 4.0 - dcx as f32;
                        let fy = y as f32 + (sy as f32 + 0.5) / 4.0 - dcy as f32;
                        if fx * fx + fy * fy <= (dr as f32) * (dr as f32) {
                            hits += 1;
                        }
                    }
                }
                if hits > 0 {
                    c = mix(c, col, hits * 255 / 16);
                }
            }
            a = a * OPACITY / 255;
            pixels[i] = premultiply(c, a);
        }
    }
}

/// `over` on top of `under` with coverage `k` (0..=255), both 0xRRGGBB.
fn mix(under: u32, over: u32, k: u32) -> u32 {
    let ch = |s: u32| {
        let u = (under >> s) & 0xFF;
        let o = (over >> s) & 0xFF;
        ((o * k + u * (255 - k)) / 255) << s
    };
    ch(16) | ch(8) | ch(0)
}

/// 0xRRGGBB at alpha `a` as a premultiplied 0xAARRGGBB (BGRA in memory).
fn premultiply(c: u32, a: u32) -> u32 {
    let ch = |s: u32| (((c >> s) & 0xFF) * a / 255) << s;
    (a << 24) | ch(16) | ch(8) | ch(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn colours_blend_and_premultiply() {
        assert_eq!(mix(0x000000, 0xFFFFFF, 255), 0xFFFFFF);
        assert_eq!(mix(0x000000, 0xFFFFFF, 0), 0x000000);
        assert_eq!(premultiply(0xFF8000, 255), 0xFFFF8000);
        assert_eq!(premultiply(0xFF8000, 0), 0);
        assert_eq!(premultiply(0xFFFFFF, 128), 0x80808080);
        assert_eq!(rgb(0x112233), COLORREF(0x332211));
    }

    /// The pixels over a light grey desktop, as the user would see them.
    fn over_grey(l: &Layout, pixels: &[u32]) -> crate::frame::Bgra {
        let mut data = Vec::with_capacity(pixels.len() * 4);
        for p in pixels {
            let a = p >> 24;
            for s in [0, 8, 16] {
                let c = (p >> s) & 0xFF; // premultiplied
                data.push((c + 0xD0 * (255 - a) / 255) as u8);
            }
            data.push(255);
        }
        crate::frame::Bgra {
            width: l.width as u32,
            height: l.height as u32,
            data,
        }
    }

    #[test]
    fn the_pill_and_bubble_are_drawn_with_round_transparent_corners() {
        let pill = Pill {
            dot: 0xF76B15,
            text: "Working: Opening Notepad".into(),
        };
        let bubble = "I opened Notepad and typed your list. Anything else?";
        for scale in [1.0, 1.5] {
            let (l, img) = render(scale, Some(&pill), Some(bubble), |_, l, px| {
                let at = |x: i32, y: i32| px[(y * l.width + x) as usize];
                let p = l.pill.unwrap();
                assert_eq!(at(0, l.height - 1) >> 24, 0, "outside the pill's round corner");
                let mid = at((p.left + p.right) / 2, (p.top + p.bottom) / 2);
                assert_eq!(mid >> 24, OPACITY, "inside the pill");
                let (dx, dy, _) = l.dot;
                assert_ne!(
                    at(dx, dy) & 0xFFFFFF,
                    premultiply(BACKGROUND, OPACITY) & 0xFFFFFF,
                    "the dot"
                );
                let b = l.bubble.unwrap();
                assert!(b.bottom <= p.top, "the bubble sits above the pill");
                assert!(l.width >= p.right - p.left && l.width >= b.right - b.left);
                (
                    Layout {
                        bubble: l.bubble,
                        pill: l.pill,
                        ..*l
                    },
                    over_grey(l, px),
                )
            })
            .unwrap();
            // FREEFALL_SAVE_OVERLAY=dir saves what it looks like, to look at.
            if let Some(dir) = std::env::var_os("FREEFALL_SAVE_OVERLAY") {
                crate::win::init().unwrap();
                let jpeg = crate::win::jpeg::Jpeg::new().unwrap().encode(&img).unwrap();
                let path = std::path::Path::new(&dir).join(format!("overlay-{}.jpg", (scale * 100.0) as u32));
                std::fs::write(path, jpeg).unwrap();
            }
            assert!(l.height > 0);
        }
    }
}
