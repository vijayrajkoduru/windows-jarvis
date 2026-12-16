//! Windows.Graphics.Capture. Full screen (the default): one capture item for
//! the chosen monitor. Private mode (opt-in): one item per top-level window of
//! the bound app instance, composited on black; no window means no frame,
//! and a failed window capture means no frame (never a fallback to the
//! monitor). D3D11 staging readback, then JPEG through WIC.
//!
//! Capture sessions stay open between frames, so Windows keeps its yellow
//! capture border around what is being shared for the whole run: the
//! system's own live indicator, next to the client's disclosure line.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use freefall_client_core::backend::{Capture, Frame};
use freefall_client_core::privacy::{CapturePlan, TargetBinding, WindowInfo};
use freefall_client_core::protocol::DisplayInfo;
use windows::Graphics::Capture::{
    Direct3D11CaptureFrame, Direct3D11CaptureFramePool, GraphicsCaptureItem, GraphicsCaptureSession,
};
use windows::Graphics::DirectX::Direct3D11::IDirect3DDevice;
use windows::Graphics::DirectX::DirectXPixelFormat;
use windows::Graphics::SizeInt32;
use windows::Win32::Foundation::{HMODULE, LPARAM, RECT};
use windows::Win32::Graphics::Direct3D::D3D_DRIVER_TYPE_HARDWARE;
use windows::Win32::Graphics::Direct3D11::{
    D3D11_CPU_ACCESS_READ, D3D11_CREATE_DEVICE_BGRA_SUPPORT, D3D11_MAP_READ, D3D11_MAPPED_SUBRESOURCE,
    D3D11_SDK_VERSION, D3D11_TEXTURE2D_DESC, D3D11_USAGE_STAGING, D3D11CreateDevice, ID3D11Device, ID3D11DeviceContext,
    ID3D11Multithread, ID3D11Texture2D,
};
use windows::Win32::Graphics::Dxgi::IDXGIDevice;
use windows::Win32::Graphics::Gdi::{
    EnumDisplayMonitors, GetMonitorInfoW, HDC, HMONITOR, MONITOR_DEFAULTTONEAREST, MONITORINFO, MonitorFromWindow,
};
use windows::Win32::System::Threading::GetCurrentProcessId;
use windows::Win32::System::WinRT::Direct3D11::{CreateDirect3D11DeviceFromDXGIDevice, IDirect3DDxgiInterfaceAccess};
use windows::Win32::System::WinRT::Graphics::Capture::IGraphicsCaptureItemInterop;
use windows::Win32::UI::WindowsAndMessaging::{GetForegroundWindow, IsIconic, MONITORINFOF_PRIMARY};
use windows::core::{BOOL, Interface};

use super::jpeg::Jpeg;
use super::probe;
use crate::frame::{self, Bgra, Layer};
use crate::winlist;

const FORMAT: DirectXPixelFormat = DirectXPixelFormat::B8G8R8A8UIntNormalized;
const FIRST_FRAME_WAIT: Duration = Duration::from_secs(2);
/// Buffers in each frame pool. Windows fills a free one at the next
/// composition after a change; while all are full it holds the newest change
/// back and delivers it as soon as one is freed (measured on Windows 11:
/// 3 to 14 ms after the free, with nothing else changing).
const BUFFERS: i32 = 2;
/// How long to wait for a change Windows held back while the pool was full.
/// It comes at the next composition; a screen that stopped changing sends
/// nothing, and then the frame already taken is the current one.
const HELD_FRAME_WAIT: Duration = Duration::from_millis(100);

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("capture: {what}: {e}")
}

struct D3d {
    device: ID3D11Device,
    context: ID3D11DeviceContext,
    winrt: IDirect3DDevice,
}

impl D3d {
    fn new() -> Result<D3d, String> {
        let mut device: Option<ID3D11Device> = None;
        let mut context: Option<ID3D11DeviceContext> = None;
        // SAFETY: out pointers are valid for the call.
        unsafe {
            D3D11CreateDevice(
                None,
                D3D_DRIVER_TYPE_HARDWARE,
                HMODULE::default(),
                D3D11_CREATE_DEVICE_BGRA_SUPPORT,
                None,
                D3D11_SDK_VERSION,
                Some(&mut device),
                None,
                Some(&mut context),
            )
        }
        .map_err(err("D3D11 device"))?;
        let device = device.ok_or("capture: no D3D11 device")?;
        let context = context.ok_or("capture: no D3D11 context")?;
        // The frame pools are free-threaded: Windows uses this device from its
        // capture thread while ours copies and maps on the immediate context.
        // The immediate context is not thread-safe on its own.
        let guard: ID3D11Multithread = context.cast().map_err(err("D3D11 multithread"))?;
        // SAFETY: a valid context; the call only sets a flag.
        let _ = unsafe { guard.SetMultithreadProtected(true) };
        let dxgi: IDXGIDevice = device.cast().map_err(err("DXGI device"))?;
        // SAFETY: a valid DXGI device.
        let winrt: IDirect3DDevice = unsafe { CreateDirect3D11DeviceFromDXGIDevice(&dxgi) }
            .and_then(|i| i.cast())
            .map_err(err("WinRT device"))?;
        Ok(D3d { device, context, winrt })
    }

    fn read(&self, texture: &ID3D11Texture2D, size: SizeInt32) -> Result<Bgra, String> {
        let mut desc = D3D11_TEXTURE2D_DESC::default();
        // SAFETY: valid out pointer; the staging texture is created, copied,
        // mapped and unmapped on this thread, and read only while mapped.
        unsafe {
            texture.GetDesc(&mut desc);
            desc.Usage = D3D11_USAGE_STAGING;
            desc.BindFlags = 0;
            desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ.0 as u32;
            desc.MiscFlags = 0;
            let mut staging: Option<ID3D11Texture2D> = None;
            self.device
                .CreateTexture2D(&desc, None, Some(&mut staging))
                .map_err(err("staging texture"))?;
            let staging = staging.ok_or("capture: no staging texture")?;
            self.context.CopyResource(&staging, texture);
            let mut mapped = D3D11_MAPPED_SUBRESOURCE::default();
            self.context
                .Map(&staging, 0, D3D11_MAP_READ, 0, Some(&mut mapped))
                .map_err(err("map"))?;
            let w = (size.Width.max(1) as u32).min(desc.Width);
            let h = (size.Height.max(1) as u32).min(desc.Height);
            let pitch = mapped.RowPitch as usize;
            let row = w as usize * 4;
            // D3D11 guarantees `pitch` bytes per row except the last, which
            // may end right after its pixels: never claim more than that.
            let img = if mapped.pData.is_null() || h == 0 || row == 0 || pitch < row {
                Err("capture: short texture readback".into())
            } else {
                let len = pitch * (h as usize - 1) + row;
                let bytes = std::slice::from_raw_parts(mapped.pData as *const u8, len);
                Bgra::from_rows(w, h, pitch, bytes)
            };
            self.context.Unmap(&staging, 0);
            img
        }
    }
}

/// One open capture: an item (monitor or window), its frame pool and session,
/// and the last frame (Windows only sends a frame when something changed).
struct Stream {
    pool: Direct3D11CaptureFramePool,
    session: GraphicsCaptureSession,
    size: SizeInt32,
    last: Option<Bgra>,
}

impl Stream {
    fn open(d3d: &D3d, item: GraphicsCaptureItem) -> Result<Stream, String> {
        let size = item.Size().map_err(err("item size"))?;
        let pool = Direct3D11CaptureFramePool::CreateFreeThreaded(&d3d.winrt, FORMAT, BUFFERS, size)
            .map_err(err("frame pool"))?;
        let session = pool.CreateCaptureSession(&item).map_err(err("session"))?;
        session.StartCapture().map_err(err("start"))?;
        Ok(Stream {
            pool,
            session,
            size,
            last: None,
        })
    }

    /// Take every frame Windows queued and keep the newest; the older ones
    /// are closed, which frees their buffers. Also whether the pool was full.
    fn drain(&self) -> (Option<Direct3D11CaptureFrame>, bool) {
        let mut newest = None;
        let mut taken = 0;
        while let Ok(f) = self.pool.TryGetNextFrame() {
            taken += 1;
            if let Some(old) = newest.replace(f) {
                let _ = old.Close();
            }
        }
        (newest, taken >= BUFFERS)
    }

    /// The current frame: the newest Windows queued, read back. Waits for
    /// the first frame; later, an unchanged screen reuses the previous one.
    ///
    /// A full pool means a later change may be held back, and the newest
    /// queued frame is then out of date (the brain would plan on a screen
    /// that is gone). Draining freed a buffer, so the held change arrives at
    /// the next composition: wait briefly for it.
    fn latest(&mut self, d3d: &D3d) -> Result<&Bgra, String> {
        let deadline = Instant::now()
            + if self.last.is_none() {
                FIRST_FRAME_WAIT
            } else {
                Duration::ZERO
            };
        loop {
            let (mut newest, full) = self.drain();
            if full {
                let until = Instant::now() + HELD_FRAME_WAIT;
                loop {
                    if let (Some(f), _) = self.drain() {
                        if let Some(old) = newest.replace(f) {
                            let _ = old.Close();
                        }
                        break;
                    }
                    if Instant::now() >= until {
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(2));
                }
            }
            if let Some(f) = newest {
                let content = f.ContentSize().map_err(err("content size"))?;
                if !frame::has_pixels(content.Width, content.Height) {
                    // A minimized or mid-resize window sends an empty frame:
                    // skip it (Recreate would fail with E_INVALIDARG) and keep
                    // the last frame, as for an unchanged screen.
                    let _ = f.Close();
                } else {
                    let surface = f.Surface().map_err(err("surface"))?;
                    let access: IDirect3DDxgiInterfaceAccess = surface.cast().map_err(err("surface access"))?;
                    // SAFETY: the surface wraps a D3D11 texture on our device.
                    let texture: ID3D11Texture2D = unsafe { access.GetInterface() }.map_err(err("texture"))?;
                    let img = d3d.read(&texture, content);
                    let _ = f.Close();
                    if content.Width != self.size.Width || content.Height != self.size.Height {
                        // The window or monitor changed size: new buffers for the next frames.
                        self.pool
                            .Recreate(&d3d.winrt, FORMAT, BUFFERS, content)
                            .map_err(err("recreate"))?;
                        self.size = content;
                    }
                    self.last = Some(img?);
                }
            }
            if self.last.is_some() || Instant::now() >= deadline {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        self.last
            .as_ref()
            .ok_or_else(|| "capture: Windows.Graphics.Capture sent no frame".into())
    }
}

impl Drop for Stream {
    fn drop(&mut self) {
        let _ = self.session.Close();
        let _ = self.pool.Close();
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
struct Monitor {
    handle: HMONITOR,
    /// `[left, top, right, bottom]`, physical pixels.
    rect: [i32; 4],
}

unsafe extern "system" fn collect_monitor(m: HMONITOR, _: HDC, _: *mut RECT, lparam: LPARAM) -> BOOL {
    // SAFETY: lparam is the &mut Vec<(HMONITOR, bool, RECT)> passed below.
    let out = unsafe { &mut *(lparam.0 as *mut Vec<(HMONITOR, bool, RECT)>) };
    let mut info = MONITORINFO {
        cbSize: size_of::<MONITORINFO>() as u32,
        ..Default::default()
    };
    // SAFETY: valid monitor handle from the enumeration and a sized struct.
    if unsafe { GetMonitorInfoW(m, &mut info) }.as_bool() {
        out.push((m, info.dwFlags & MONITORINFOF_PRIMARY != 0, info.rcMonitor));
    }
    BOOL(1)
}

/// Monitors, the primary first: display 1 is the primary monitor.
fn monitors() -> Vec<Monitor> {
    let mut found: Vec<(HMONITOR, bool, RECT)> = Vec::new();
    // SAFETY: the callback only pushes into `found`, which outlives the call.
    let _ = unsafe { EnumDisplayMonitors(None, None, Some(collect_monitor), LPARAM(&mut found as *mut _ as isize)) };
    found.sort_by_key(|(_, primary, r)| (!primary, r.left, r.top));
    found
        .into_iter()
        .map(|(handle, _, r)| Monitor {
            handle,
            rect: [r.left, r.top, r.right, r.bottom],
        })
        .collect()
}

pub struct WinCapture {
    d3d: D3d,
    jpeg: Jpeg,
    monitors: Vec<Monitor>,
    /// Open streams: monitors keyed by -(display id), windows by HWND.
    streams: HashMap<isize, Stream>,
    /// Private mode: the bound app instance. None: full screen only.
    target: Option<TargetBinding>,
}

impl WinCapture {
    pub fn new(target: Option<TargetBinding>) -> Result<WinCapture, String> {
        if !GraphicsCaptureSession::IsSupported().unwrap_or(false) {
            return Err("capture: Windows.Graphics.Capture is not supported here (Windows 10 1903 or later)".into());
        }
        let monitors = monitors();
        if monitors.is_empty() {
            return Err("capture: no monitor".into());
        }
        Ok(WinCapture {
            d3d: D3d::new()?,
            jpeg: Jpeg::new()?,
            monitors,
            streams: HashMap::new(),
            target,
        })
    }

    fn interop() -> Result<IGraphicsCaptureItemInterop, String> {
        windows::core::factory::<GraphicsCaptureItem, IGraphicsCaptureItemInterop>().map_err(err("interop"))
    }

    /// Re-enumerate monitors and drop streams whose layout moved (#748).
    /// The session calls this at the top of every capture cycle, so
    /// bounds, the display list and the frame crop can never disagree
    /// with live window/input coordinates. Cheap (EnumDisplayMonitors
    /// only); a failed enumeration keeps the last known layout.
    fn refresh_layout(&mut self) {
        let fresh = monitors();
        if fresh.is_empty() {
            return;
        }
        let old_pairs: Vec<(isize, [i32; 4])> = self.monitors.iter().map(|m| (m.handle.0 as isize, m.rect)).collect();
        let new_pairs: Vec<(isize, [i32; 4])> = fresh.iter().map(|m| (m.handle.0 as isize, m.rect)).collect();
        for key in winlist::stale_monitor_keys(&old_pairs, &new_pairs) {
            self.streams.remove(&key);
        }
        self.monitors = fresh;
    }

    fn monitor_stream(&mut self, display: u32) -> Result<(&Bgra, [i32; 4]), String> {
        self.refresh_layout();
        let m = *self
            .monitors
            .get(display.wrapping_sub(1) as usize)
            .ok_or("capture: unknown display")?;
        let key = -(display as isize);
        // Only the screen that is shown is captured (and has Windows' border).
        self.streams.retain(|k, _| *k >= 0 || *k == key);
        if !self.streams.contains_key(&key) {
            // SAFETY: a monitor handle from EnumDisplayMonitors.
            let item: GraphicsCaptureItem =
                unsafe { Self::interop()?.CreateForMonitor(m.handle) }.map_err(err("monitor item"))?;
            self.streams.insert(key, Stream::open(&self.d3d, item)?);
        }
        let d3d = &self.d3d;
        let img = self.streams.get_mut(&key).unwrap().latest(d3d)?;
        Ok((img, m.rect))
    }

    fn window_image(&mut self, hwnd: isize) -> Result<&Bgra, String> {
        if !self.streams.contains_key(&hwnd) {
            // SAFETY: a top-level window handle of the bound target, checked by the caller.
            let item: GraphicsCaptureItem =
                unsafe { Self::interop()?.CreateForWindow(probe::hwnd(hwnd)) }.map_err(err("window item"))?;
            self.streams.insert(hwnd, Stream::open(&self.d3d, item)?);
        }
        let d3d = &self.d3d;
        self.streams.get_mut(&hwnd).unwrap().latest(d3d)
    }

    fn encode(&self, img: Bgra, owner: Option<TargetBinding>) -> Result<Frame, String> {
        let img = frame::downscale(img, frame::MAX_WIDTH);
        Ok(Frame {
            jpeg: self.jpeg.encode(&img)?,
            width: img.width,
            height: img.height,
            owner,
        })
    }
}

fn intersect(a: [f64; 4], b: [f64; 4]) -> Option<[f64; 4]> {
    let x1 = a[0].max(b[0]);
    let y1 = a[1].max(b[1]);
    let x2 = (a[0] + a[2]).min(b[0] + b[2]);
    let y2 = (a[1] + a[3]).min(b[1] + b[3]);
    (x2 > x1 && y2 > y1).then_some([x1, y1, x2 - x1, y2 - y1])
}

impl Capture for WinCapture {
    fn refresh(&mut self) {
        self.refresh_layout();
    }

    /// Closing every stream ends the capture sessions and Windows' yellow
    /// border with them; the next grab opens them again.
    fn pause(&mut self) {
        self.streams.clear();
    }

    fn displays(&self) -> Vec<DisplayInfo> {
        // Per-monitor DPI aware: points are physical pixels on Windows.
        self.monitors
            .iter()
            .enumerate()
            .map(|(i, m)| DisplayInfo {
                id: i as u32 + 1,
                width_pt: (m.rect[2] - m.rect[0]) as f64,
                height_pt: (m.rect[3] - m.rect[1]) as f64,
                scale: 1.0,
                origin: [m.rect[0] as f64, m.rect[1] as f64],
            })
            .collect()
    }

    fn display_bounds(&self, display: u32) -> Option<[f64; 4]> {
        // Layout is refreshed by the session (refresh()) before this read
        // each capture cycle; never the startup layout (#748).
        let m = self.monitors.get(display.checked_sub(1)? as usize)?;
        Some([
            m.rect[0] as f64,
            m.rect[1] as f64,
            (m.rect[2] - m.rect[0]) as f64,
            (m.rect[3] - m.rect[1]) as f64,
        ])
    }

    /// The desktop and the taskbar belong to no screen in particular, and
    /// JARVIS' own windows are not what it works in.
    fn front_display(&self) -> Option<u32> {
        // SAFETY: plain queries; a window that just closed gives no monitor of ours.
        let monitor = unsafe {
            let front = GetForegroundWindow();
            if front.is_invalid() || IsIconic(front).as_bool() || probe::pid_of(front) == GetCurrentProcessId() {
                return None;
            }
            if winlist::is_shell(&probe::class_of(front)) {
                return None;
            }
            MonitorFromWindow(front, MONITOR_DEFAULTTONEAREST)
        };
        let index = self.monitors.iter().position(|m| m.handle == monitor)?;
        Some(index as u32 + 1)
    }

    fn windows(&self) -> Vec<WindowInfo> {
        probe::windows().into_iter().map(|(_, w)| w).collect()
    }

    fn grab(&mut self, display: u32, plan: &CapturePlan) -> Result<Frame, String> {
        let Some(keep) = &plan.keep else {
            // Full screen: the monitor, cropped to the plan's region.
            let (img, rect) = self.monitor_stream(display)?;
            let img = frame::crop(img, [rect[0] as f64, rect[1] as f64], plan.region)?;
            return self.encode(img, None);
        };
        // Private mode: only the bound instance's own windows, each from its
        // own capture item. Anything missing fails closed.
        let target = self.target.ok_or("capture: Private mode without a bound target")?;
        let windows = probe::windows();
        let order = winlist::paint_order(&windows, target);
        let mut wanted: Vec<(isize, [f64; 4], [f64; 4])> = Vec::new();
        for (hwnd, rect) in order {
            // The app the window belongs to (a Store app frame: the app, not the frame host).
            let (pid, _) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid || probe::start_time(pid) != Some(target.start_time) {
                return Err("capture: a window changed owner".into());
            }
            for k in keep {
                if let Some(part) = intersect(rect, *k) {
                    wanted.push((hwnd, rect, part));
                }
            }
        }
        if wanted.is_empty() {
            return Err("capture: no window of the target app on screen".into());
        }
        // Close streams of windows that are gone; the monitor streams stay.
        let live: Vec<isize> = wanted.iter().map(|(h, _, _)| *h).collect();
        self.streams.retain(|k, _| *k < 0 || live.contains(k));
        let mut images: Vec<(Bgra, [f64; 4], [f64; 4])> = Vec::new();
        for (hwnd, rect, part) in wanted {
            let img = self.window_image(hwnd)?.clone();
            // Checked again after the read: a Store frame can be handed to
            // another app between the check above and the capture. Its pixels
            // are dropped, never composited.
            let (pid, _) = probe::owner_of(probe::hwnd(hwnd));
            if pid != target.pid || probe::start_time(pid) != Some(target.start_time) {
                self.streams.remove(&hwnd);
                continue;
            }
            images.push((img, rect, part));
        }
        if images.is_empty() {
            return Err("capture: no window of the target app on screen".into());
        }
        let layers: Vec<Layer> = images
            .iter()
            .map(|(image, rect, part)| Layer {
                image,
                origin: [rect[0], rect[1]],
                keep: *part,
            })
            .collect();
        let img = frame::composite(plan.region, &layers);
        self.encode(img, Some(target))
    }
}

#[cfg(test)]
mod tests {
    //! Against the real Windows.Graphics.Capture, with a window of the test's
    //! own: on screen (Windows does not compose a window wholly off it) but
    //! under every other window and never active. No keyboard or mouse input.

    use std::sync::atomic::{AtomicU32, Ordering};

    use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, WPARAM};
    use windows::Win32::Graphics::Gdi::{
        BeginPaint, CreateSolidBrush, DeleteObject, EndPaint, FillRect, InvalidateRect, PAINTSTRUCT, UpdateWindow,
    };
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::WindowsAndMessaging::{
        CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetClientRect, HWND_BOTTOM, MSG, PM_REMOVE,
        PeekMessageW, RegisterClassW, SWP_NOACTIVATE, SWP_SHOWWINDOW, SetWindowPos, TranslateMessage, WM_PAINT,
        WNDCLASSW, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW, WS_POPUP,
    };
    use windows::core::w;

    use super::*;

    /// GDI colors, 0x00BBGGRR.
    const RED: u32 = 0x0000ff;
    const GREEN: u32 = 0x00ff00;
    const BLUE: u32 = 0xff0000;
    const YELLOW: u32 = 0x00ffff;

    static COLOR: AtomicU32 = AtomicU32::new(RED);

    extern "system" fn paint_color(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
        // SAFETY: the window's own WM_PAINT, on its thread.
        unsafe {
            if msg != WM_PAINT {
                return DefWindowProcW(hwnd, msg, wp, lp);
            }
            let mut ps = PAINTSTRUCT::default();
            let dc = BeginPaint(hwnd, &mut ps);
            let mut rc = RECT::default();
            let _ = GetClientRect(hwnd, &mut rc);
            let brush = CreateSolidBrush(COLORREF(COLOR.load(Ordering::SeqCst)));
            FillRect(dc, &rc, brush);
            let _ = DeleteObject(brush.into());
            let _ = EndPaint(hwnd, &ps);
            LRESULT(0)
        }
    }

    struct ColorWindow(HWND);

    impl ColorWindow {
        fn new() -> ColorWindow {
            // SAFETY: a class and a window of this test, used on this thread.
            unsafe {
                let module = GetModuleHandleW(None).unwrap();
                let class = WNDCLASSW {
                    lpfnWndProc: Some(paint_color),
                    hInstance: module.into(),
                    lpszClassName: w!("freefall-capture-test"),
                    ..Default::default()
                };
                RegisterClassW(&class);
                let hwnd = CreateWindowExW(
                    WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
                    w!("freefall-capture-test"),
                    w!("freefall capture test"),
                    WS_POPUP,
                    40,
                    40,
                    160,
                    120,
                    None,
                    None,
                    Some(module.into()),
                    None,
                )
                .unwrap();
                let _ = SetWindowPos(
                    hwnd,
                    Some(HWND_BOTTOM),
                    40,
                    40,
                    160,
                    120,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW,
                );
                ColorWindow(hwnd)
            }
        }

        /// Repaint in `color`, then let Windows compose it.
        fn paint(&self, color: u32) {
            COLOR.store(color, Ordering::SeqCst);
            // SAFETY: this test's window, on its thread.
            unsafe {
                let _ = InvalidateRect(Some(self.0), None, false);
                let _ = UpdateWindow(self.0);
            }
            let end = Instant::now() + Duration::from_millis(150);
            while Instant::now() < end {
                let mut m = MSG::default();
                // SAFETY: this thread's message queue.
                while unsafe { PeekMessageW(&mut m, None, 0, 0, PM_REMOVE) }.as_bool() {
                    unsafe {
                        let _ = TranslateMessage(&m);
                        DispatchMessageW(&m);
                    }
                }
                std::thread::sleep(Duration::from_millis(5));
            }
        }
    }

    impl Drop for ColorWindow {
        fn drop(&mut self) {
            // SAFETY: this test's window.
            let _ = unsafe { DestroyWindow(self.0) };
        }
    }

    /// The GDI color at the center of a frame.
    fn center(img: &Bgra) -> u32 {
        let i = ((img.height / 2 * img.width + img.width / 2) * 4) as usize;
        let [b, g, r] = [img.data[i], img.data[i + 1], img.data[i + 2]];
        (b as u32) << 16 | (g as u32) << 8 | r as u32
    }

    #[test]
    fn a_change_held_back_by_a_full_pool_is_the_frame_returned() {
        if std::env::var("FREEFALL_WINDOWS_E2E").as_deref() != Ok("1") {
            eprintln!(
                "skipped: set FREEFALL_WINDOWS_E2E=1 on a Windows desktop (a small window opens under the others)"
            );
            return;
        }
        super::super::init().unwrap();
        let window = ColorWindow::new();
        window.paint(RED);
        let d3d = D3d::new().unwrap();
        // SAFETY: this test's own top-level window.
        let item = unsafe { WinCapture::interop().unwrap().CreateForWindow(window.0) }.unwrap();
        let mut stream = Stream::open(&d3d, item).unwrap();
        assert_eq!(center(stream.latest(&d3d).unwrap()), RED);

        // Two changes fill both buffers; Windows holds the third back. Before
        // the wait for it, the client sent BLUE: a screen that was gone.
        for color in [GREEN, BLUE, YELLOW] {
            window.paint(color);
        }
        assert_eq!(center(stream.latest(&d3d).unwrap()), YELLOW);

        // Nothing changed since: the same frame, and no wait for a new one.
        let start = Instant::now();
        assert_eq!(center(stream.latest(&d3d).unwrap()), YELLOW);
        assert!(start.elapsed() < HELD_FRAME_WAIT, "{:?}", start.elapsed());
    }

    /// Every screen can be shown, one after the other, and the one with the
    /// window in front is one of them. Nothing is saved or sent.
    #[test]
    #[ignore = "captures the desktop"]
    fn each_screen_can_be_the_one_shown() {
        use freefall_client_core::privacy::{CaptureScope, plan_capture};

        super::super::init().unwrap();
        let mut c = WinCapture::new(None).unwrap();
        let displays = c.displays();
        println!("in front: {:?} of {}", c.front_display(), displays.len());
        for id in displays.iter().chain(&displays).map(|d| d.id) {
            let bounds = c.display_bounds(id).unwrap();
            let plan = plan_capture(&CaptureScope::FullScreen { display: id }, bounds, &[]).unwrap();
            let started = Instant::now();
            let f = c.grab(id, &plan).unwrap();
            println!(
                "{id}: {bounds:?} as {}x{} in {:?}",
                f.width,
                f.height,
                started.elapsed()
            );
            assert!((f.width as f64 / f.height as f64 - bounds[2] / bounds[3]).abs() < 0.02);
            assert_eq!(c.streams.len(), 1, "only the screen that is shown is captured");
        }
        if let Some(front) = c.front_display() {
            assert!(displays.iter().any(|d| d.id == front));
        }
    }
}
