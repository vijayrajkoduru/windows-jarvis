//! The real Windows backends. Compiled on Windows only; every decision they
//! make lives in the OS-neutral modules next to this one, tested on any OS.

pub mod app;
pub mod authenticode;
pub mod ax;
pub mod capture;
pub mod credentials;
pub mod forms;
pub mod input;
pub mod jpeg;
pub mod keycheck;
pub mod mic;
pub mod monitor;
pub mod open;
pub mod overlay;
pub mod probe;
pub mod speech;
pub mod startup;
pub mod tabs;
pub mod tray;
pub mod update;

use freefall_client_core::backend::Backends;
use freefall_client_core::privacy::TargetBinding;
use std::sync::OnceLock;

use windows::Win32::System::Com::{COINIT_MULTITHREADED, CoIncrementMTAUsage, CoInitializeEx};
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};

use crate::winlist;

/// Per-monitor DPI awareness (every coordinate is a physical pixel) and a COM
/// apartment for the calling thread. Safe to call on every thread that runs
/// a session.
///
/// The process also holds the multithreaded apartment open for its whole
/// life (CoIncrementMTAUsage). The `windows` crate caches WinRT activation
/// factories process-wide (GraphicsCaptureSession's statics, first used in
/// WinCapture::new). Without this, when the first thread that joined the MTA
/// exited, COM tore the apartment down and the cached factory dangled: the
/// next WinCapture::new on another thread crashed in IsSupported() with an
/// access violation (found on the first run on a real Windows desktop; the
/// e2e tests run each test on its own thread, and so does a session restart).
pub fn init() -> Result<(), String> {
    static MTA: OnceLock<Result<(), String>> = OnceLock::new();
    // SAFETY: process-wide settings, called before any window or COM object.
    unsafe {
        // Fails when already set (by a manifest): fine either way.
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        MTA.get_or_init(|| {
            // The cookie is never released: the MTA lives as long as the process.
            CoIncrementMTAUsage()
                .map(|_| ())
                .map_err(|e| format!("COM: keep the MTA alive: {e}"))
        })
        .clone()?;
        let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
        if hr.is_err() {
            return Err(format!("COM: {}", windows::core::Error::from(hr)));
        }
    }
    Ok(())
}

/// The app instance for `--private NAME`: the process of the topmost visible
/// window whose executable is NAME.exe.
pub fn find_target(name: &str) -> Result<TargetBinding, String> {
    winlist::find_target(&probe::windows(), name, &probe::image_path)
}

/// Capture, UI Automation, input and the process probe. `target` is the
/// bound instance in Private mode; None for full screen.
pub fn backends(target: Option<TargetBinding>, background: bool) -> Result<Backends, String> {
    Ok(Backends {
        capture: Box::new(capture::WinCapture::new(target)?),
        ax: Box::new(ax::WinAx::new(background)?),
        input: Box::new(input::WinInput::default()),
        probe: Box::new(probe::WinProbe),
        opener: Some(Box::new(open::WinOpener::default())),
    })
}
