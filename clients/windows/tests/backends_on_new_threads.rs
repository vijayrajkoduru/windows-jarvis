//! The real backends can be built again on a new thread after an earlier
//! thread built them, dropped them and exited (a session restart, the next
//! e2e test).
//!
//! Before win::init held the multithreaded apartment open, the second
//! WinCapture::new crashed the process with an access violation in
//! GraphicsCaptureSession::IsSupported(): the `windows` crate had cached the
//! WinRT activation factory while the first thread was in the MTA, and COM
//! tore the MTA down when that thread exited. Found on the first run on a
//! real Windows desktop. Nothing here touches the keyboard or the mouse.
#![cfg(windows)]

use freefall_windows::win;

fn on_a_new_thread(f: impl FnOnce() + Send + 'static) {
    std::thread::spawn(f).join().expect("the thread panicked");
}

#[test]
fn capture_ui_automation_and_input_rebuild_on_fresh_threads() {
    for _ in 0..3 {
        on_a_new_thread(|| {
            win::init().unwrap();
            drop(win::capture::WinCapture::new(None).unwrap());
            drop(win::ax::WinAx::new(false).unwrap());
            drop(win::input::WinInput::default());
        });
    }
}

#[test]
fn init_is_safe_to_call_again_on_the_same_thread() {
    on_a_new_thread(|| {
        win::init().unwrap();
        win::init().unwrap();
        drop(win::capture::WinCapture::new(None).unwrap());
    });
}
