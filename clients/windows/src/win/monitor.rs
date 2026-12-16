//! The user-input monitor: WH_KEYBOARD_LL and WH_MOUSE_LL on a thread of its
//! own with a message loop. Every event is passed on (CallNextHookEx); a copy
//! goes to the session through a channel, via [`crate::hooks`]. Esc twice
//! stops everything; other user input while the agent works takes over.

use std::cell::Cell;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

use freefall_client_core::safety::UserEvent;
use freefall_client_core::voice::{Talk, TalkKeys};
use windows::Win32::Foundation::{HINSTANCE, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::Console::{CTRL_CLOSE_EVENT, SetConsoleCtrlHandler};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Threading::GetCurrentThreadId;
use windows::Win32::UI::Input::KeyboardAndMouse::GetAsyncKeyState;
use windows::Win32::UI::WindowsAndMessaging::{
    CallNextHookEx, DispatchMessageW, GetMessageW, HC_ACTION, KBDLLHOOKSTRUCT, MSG, MSLLHOOKSTRUCT, PostThreadMessageW,
    SetWindowsHookExW, TranslateMessage, UnhookWindowsHookEx, WH_KEYBOARD_LL, WH_MOUSE_LL, WM_QUIT,
};
use windows::core::BOOL;

use crate::hooks::{self, Pumped};

static SINK: OnceLock<Mutex<Option<Sender<UserEvent>>>> = OnceLock::new();
/// The talk keys (hold Ctrl+Space), read on the hook thread from the user's
/// own keys, and where their changes go.
static TALK: Mutex<Option<(TalkKeys, Sender<Talk>)>> = Mutex::new(None);
/// Set when GetMessageW fails on the hook thread (the hooks are gone).
static LOST: AtomicBool = AtomicBool::new(false);
/// Set by Ctrl+C or closing the console window: the run stops as on Esc
/// twice (held keys let go of, the microphone off) instead of being killed.
static CTRL_C: AtomicBool = AtomicBool::new(false);
static CTRL_C_SEEN: AtomicBool = AtomicBool::new(false);

unsafe extern "system" fn console_ctrl(kind: u32) -> BOOL {
    // The first Ctrl+C or Ctrl+Break stops cleanly; a second one, while the
    // run cannot stop (a brain that does not answer), ends the process.
    if CTRL_C_SEEN.swap(true, Ordering::SeqCst) && kind != CTRL_CLOSE_EVENT {
        return BOOL(0);
    }
    eprintln!("stopping, as on Esc twice (press Ctrl+C again to end at once)");
    CTRL_C.store(true, Ordering::SeqCst);
    if kind == CTRL_CLOSE_EVENT {
        // Windows ends the process when this returns: give the session a
        // moment to let go of held keys.
        std::thread::sleep(Duration::from_millis(500));
    }
    BOOL(1)
}

/// Ctrl+C, Ctrl+Break and closing the console stop the run as on Esc twice.
pub fn catch_ctrl_c() {
    // SAFETY: registers a handler that only sets flags and sleeps.
    let _ = unsafe { SetConsoleCtrlHandler(Some(console_ctrl), true) };
}
static CLOCK: OnceLock<Instant> = OnceLock::new();

fn now() -> f64 {
    CLOCK.get_or_init(Instant::now).elapsed().as_secs_f64()
}

/// Key or button presses and scrolls by the user (not the agent's own
/// tagged input), counted on the hook thread. Drive mode reads it between
/// typed characters to stop a long line at once (`keys::TypingWatch`); the
/// events still go to the session, which decides Esc twice or a takeover.
static USER_INPUT: AtomicU64 = AtomicU64::new(0);

/// The user-input count; `u64::MAX` once the hooks are lost (Esc twice can
/// no longer be seen, so typing stops).
pub fn user_input_count() -> u64 {
    if LOST.load(Ordering::SeqCst) {
        return u64::MAX;
    }
    USER_INPUT.load(Ordering::SeqCst)
}

fn forward(e: Option<UserEvent>) {
    if let Some(e) = &e
        && hooks::counts_as_user_input(e)
    {
        USER_INPUT.fetch_add(1, Ordering::SeqCst);
    }
    if let (Some(e), Some(sink)) = (e, SINK.get())
        && let Ok(guard) = sink.lock()
        && let Some(tx) = guard.as_ref()
    {
        let _ = tx.send(e);
    }
}

unsafe extern "system" fn keyboard(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        // SAFETY: for HC_ACTION, lparam points to a KBDLLHOOKSTRUCT.
        let k = unsafe { &*(lparam.0 as *const KBDLLHOOKSTRUCT) };
        forward(hooks::keyboard(wparam.0 as u32, k.vkCode, k.dwExtraInfo, now()));
        if let Some((key, down)) = hooks::talk_key(wparam.0 as u32, k.vkCode, k.dwExtraInfo)
            && let Ok(mut talk) = TALK.lock()
            && let Some((keys, tx)) = talk.as_mut()
            && let Some(change) = keys.key(key, down)
        {
            let _ = tx.send(change);
        }
    }
    // SAFETY: always pass the event on; the monitor never swallows input.
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

unsafe extern "system" fn mouse(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    if code == HC_ACTION as i32 {
        // SAFETY: for HC_ACTION, lparam points to an MSLLHOOKSTRUCT.
        let m = unsafe { &*(lparam.0 as *const MSLLHOOKSTRUCT) };
        forward(hooks::mouse(wparam.0 as u32, m.dwExtraInfo, now()));
    }
    // SAFETY: as above.
    unsafe { CallNextHookEx(None, code, wparam, lparam) }
}

pub struct Monitor {
    rx: Receiver<UserEvent>,
    thread: u32,
    talk: Option<Receiver<Talk>>,
    /// When the current talk started, as `drain_talk` saw it.
    talk_since: Cell<Option<Instant>>,
}

/// Windows updates the key state the physical check reads only after the
/// hooks have seen the key: right after a press it may not show yet.
const PHYSICAL_CHECK_AFTER: Duration = Duration::from_millis(300);

impl Monitor {
    /// Install both hooks. One monitor per process.
    pub fn start() -> Result<Monitor, String> {
        let (tx, rx) = channel();
        let sink = SINK.get_or_init(|| Mutex::new(None));
        *sink.lock().map_err(|_| "monitor: poisoned")? = Some(tx);
        now();
        let (ready_tx, ready_rx) = channel::<Result<u32, String>>();
        std::thread::Builder::new()
            .name("freefall-input-monitor".into())
            .spawn(move || {
                // SAFETY: hooks are installed and removed on this thread, which
                // runs the message loop they need.
                unsafe {
                    let module = GetModuleHandleW(None).ok().map(|m| HINSTANCE(m.0));
                    let kb = SetWindowsHookExW(WH_KEYBOARD_LL, Some(keyboard), module, 0);
                    let ms = SetWindowsHookExW(WH_MOUSE_LL, Some(mouse), module, 0);
                    let (kb, ms) = match (kb, ms) {
                        (Ok(kb), Ok(ms)) => (kb, ms),
                        (kb, ms) => {
                            if let Ok(h) = kb {
                                let _ = UnhookWindowsHookEx(h);
                            }
                            if let Ok(h) = ms {
                                let _ = UnhookWindowsHookEx(h);
                            }
                            let _ = ready_tx.send(Err("monitor: cannot install the low-level hooks".into()));
                            return;
                        }
                    };
                    let _ = ready_tx.send(Ok(GetCurrentThreadId()));
                    let mut msg = MSG::default();
                    loop {
                        match hooks::pumped(GetMessageW(&mut msg, None, 0, 0).0) {
                            Pumped::Message => {
                                let _ = TranslateMessage(&msg);
                                DispatchMessageW(&msg);
                            }
                            Pumped::Quit => break,
                            Pumped::Failed => {
                                // Never spin on -1: end the loop and stop the session.
                                LOST.store(true, Ordering::SeqCst);
                                break;
                            }
                        }
                    }
                    let _ = UnhookWindowsHookEx(kb);
                    let _ = UnhookWindowsHookEx(ms);
                }
            })
            .map_err(|e| format!("monitor: {e}"))?;
        let thread = ready_rx
            .recv_timeout(Duration::from_secs(5))
            .map_err(|_| "monitor: hook thread did not start")??;
        Ok(Monitor {
            rx,
            thread,
            talk: None,
            talk_since: Cell::new(None),
        })
    }

    /// Watch the talk keys (hold Ctrl+Space) from now on (`--voice`).
    pub fn listen_for_talk(&mut self) -> Result<(), String> {
        let (tx, rx) = channel();
        *TALK.lock().map_err(|_| "monitor: poisoned")? = Some((TalkKeys::default(), tx));
        self.talk = Some(rx);
        Ok(())
    }

    /// Talk changes since the last call. While talking, the keyboard's own
    /// state is checked too: a release the hooks missed (an elevated window
    /// had focus) still ends talking, so the microphone is never left on.
    pub fn drain_talk(&self) -> Vec<Talk> {
        let Some(rx) = &self.talk else { return Vec::new() };
        let mut changes: Vec<Talk> = rx.try_iter().collect();
        for change in &changes {
            self.talk_since.set((*change == Talk::Start).then(Instant::now));
        }
        if self
            .talk_since
            .get()
            .is_some_and(|since| since.elapsed() >= PHYSICAL_CHECK_AFTER)
            && let Ok(mut talk) = TALK.lock()
            && let Some((keys, _)) = talk.as_mut()
            && keys.talking()
        {
            // SAFETY: reads key state only.
            let held = |vk: u32| unsafe { GetAsyncKeyState(vk as i32) } < 0;
            if let Some(change) = keys.physical(held(hooks::VK_CONTROL), held(hooks::VK_SPACE)) {
                self.talk_since.set(None);
                changes.push(change);
            }
        }
        changes
    }

    /// Everything the user did since the last call. If the hook thread died,
    /// Esc twice can no longer be seen: report it as pressed (fail-safe).
    pub fn drain(&self) -> Vec<UserEvent> {
        let mut events: Vec<UserEvent> = self.rx.try_iter().collect();
        if stop_requested() {
            events.extend(hooks::hooks_lost(now()));
        }
        events
    }
}

/// The hooks died or Ctrl+C was pressed since the last call: either way the
/// run stops as on Esc twice. Both flags are cleared.
fn stop_requested() -> bool {
    let lost = LOST.swap(false, Ordering::SeqCst);
    let ctrl_c = CTRL_C.swap(false, Ordering::SeqCst);
    lost || ctrl_c
}

impl Drop for Monitor {
    fn drop(&mut self) {
        if let Some(sink) = SINK.get()
            && let Ok(mut g) = sink.lock()
        {
            *g = None;
        }
        if let Ok(mut talk) = TALK.lock() {
            *talk = None;
        }
        // SAFETY: ends the hook thread's message loop; it unhooks itself.
        unsafe {
            let _ = PostThreadMessageW(self.thread, WM_QUIT, WPARAM(0), LPARAM(0));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use windows::Win32::System::Console::{CTRL_BREAK_EVENT, CTRL_C_EVENT};

    #[test]
    fn the_first_ctrl_c_stops_the_run_and_the_second_ends_the_process() {
        // SAFETY: the handler only sets flags (and sleeps on a close).
        let handled = |kind| unsafe { console_ctrl(kind) }.as_bool();
        assert!(handled(CTRL_C_EVENT), "the first one is handled: no kill");
        assert!(stop_requested(), "the run sees Esc twice");
        assert!(!stop_requested(), "once");
        assert!(
            !handled(CTRL_BREAK_EVENT),
            "the second goes to Windows: the process ends"
        );
        assert!(!stop_requested());
        assert!(
            handled(CTRL_CLOSE_EVENT),
            "closing the console still lets go of held keys first"
        );
        assert!(stop_requested());
        CTRL_C_SEEN.store(false, Ordering::SeqCst);
    }
}
