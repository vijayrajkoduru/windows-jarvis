//! Shows a [`Form`] as a modeless dialog on the app's UI thread: the tray,
//! the overlay and other forms keep working while it is open. The app's
//! message loop passes messages through [`is_dialog_message`] so Tab, Enter
//! and Esc work. A button press calls the form's handler with what the user
//! entered; Esc, the close box and a countdown that runs out are a press of
//! IDCANCEL or TIMED_OUT, and always close the form.

use std::cell::RefCell;
use std::collections::HashMap;

use windows::Win32::Foundation::{HWND, LPARAM, WPARAM};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateDialogIndirectParamW, DLGTEMPLATE, DestroyWindow, GWLP_USERDATA, GetDlgItemTextW, GetWindowLongPtrW,
    IsDialogMessageW, KillTimer, MSG, PostMessageW, SW_SHOW, SendDlgItemMessageW, SetDlgItemTextW, SetForegroundWindow,
    SetTimer, SetWindowLongPtrW, ShowWindow, WM_APP, WM_CLOSE, WM_COMMAND, WM_INITDIALOG, WM_NCDESTROY, WM_TIMER,
};
use windows::core::HSTRING;

use crate::forms::{Field, Form, IDCANCEL, TIMED_OUT, template};

const BM_GETCHECK: u32 = 0x00F0;
const BM_SETCHECK: u32 = 0x00F1;
const BST_CHECKED: usize = 1;
const CB_ADDSTRING: u32 = 0x0143;
const CB_GETCURSEL: u32 = 0x0147;
const CB_SETCURSEL: u32 = 0x014E;
const BN_CLICKED: u32 = 0;
/// Close without calling the handler (the session answered for the user).
const WM_DISMISS: u32 = WM_APP + 40;
const COUNTDOWN_TIMER: usize = 1;

/// What the user entered, by control id.
#[derive(Default, Debug)]
pub struct Values {
    texts: HashMap<u16, String>,
    selected: HashMap<u16, usize>,
    checked: HashMap<u16, bool>,
}

impl Values {
    pub fn text(&self, id: u16) -> &str {
        self.texts.get(&id).map(String::as_str).unwrap_or("")
    }
    pub fn selected(&self, id: u16) -> usize {
        self.selected.get(&id).copied().unwrap_or(0)
    }
    pub fn checked(&self, id: u16) -> bool {
        self.checked.get(&id).copied().unwrap_or(false)
    }
}

/// What a handler may do to its own form while it is open.
pub struct Ctx {
    hwnd: HWND,
}

impl Ctx {
    pub fn set_status(&self, id: u16, text: &str) {
        set_text(self.hwnd, id, text);
    }
    pub fn set_text(&self, id: u16, text: &str) {
        set_text(self.hwnd, id, text);
    }
    pub fn hwnd(&self) -> HWND {
        self.hwnd
    }
}

pub enum Action {
    Close,
    Stay,
}

pub type Handler = Box<dyn FnMut(&Ctx, u16, &Values) -> Action>;

struct State {
    form: Form,
    handler: Handler,
    remaining: Option<u32>,
    status_id: Option<u16>,
}

thread_local! {
    static OPEN: RefCell<Vec<isize>> = const { RefCell::new(Vec::new()) };
}

/// Set the text of control id of an open form (a status line after background work).
pub fn set_text(hwnd: HWND, id: u16, text: &str) {
    // SAFETY: a control of a live dialog; the string outlives the call.
    let _ = unsafe { SetDlgItemTextW(hwnd, id as i32, &HSTRING::from(text)) };
}

/// Open `form`. Returns its window, for [`dismiss`].
pub fn open(form: Form, handler: Handler) -> Result<HWND, String> {
    let words = template(&form);
    let status_id = form.fields.iter().find_map(|f| match f {
        Field::Status { id, .. } => Some(*id),
        _ => None,
    });
    let state = Box::into_raw(Box::new(State {
        remaining: form.countdown,
        form,
        handler,
        status_id,
    }));
    // SAFETY: the template is a valid DLGTEMPLATE (forms::template) that
    // lives through the call; `state` is freed in WM_NCDESTROY, or here if
    // no window was made.
    unsafe {
        let module = GetModuleHandleW(None).map_err(|e| e.to_string())?;
        let hwnd = CreateDialogIndirectParamW(
            Some(module.into()),
            words.as_ptr() as *const DLGTEMPLATE,
            None,
            Some(dialog_proc),
            LPARAM(state as isize),
        );
        let hwnd = match hwnd {
            Ok(h) if !h.is_invalid() => h,
            other => {
                drop(Box::from_raw(state));
                return Err(format!("could not open a window: {:?}", other.err()));
            }
        };
        OPEN.with(|o| o.borrow_mut().push(hwnd.0 as isize));
        let _ = ShowWindow(hwnd, SW_SHOW);
        let _ = SetForegroundWindow(hwnd);
        Ok(hwnd)
    }
}

/// Close a form without calling its handler.
pub fn dismiss(hwnd: HWND) {
    // SAFETY: posting to a window that may already be gone is harmless.
    let _ = unsafe { PostMessageW(Some(hwnd), WM_DISMISS, WPARAM(0), LPARAM(0)) };
}

/// For the app's message loop: true when an open form took the message
/// (Tab, Enter, Esc).
pub fn is_dialog_message(msg: &MSG) -> bool {
    let open: Vec<isize> = OPEN.with(|o| o.borrow().clone());
    open.into_iter().any(|h| {
        // SAFETY: a dialog this thread opened and has not destroyed yet.
        unsafe { IsDialogMessageW(HWND(h as *mut _), msg) }.as_bool()
    })
}

/// The form is still open (not answered, dismissed or closed).
pub fn is_open(hwnd: HWND) -> bool {
    OPEN.with(|o| o.borrow().contains(&(hwnd.0 as isize)))
}

pub fn any_open() -> bool {
    OPEN.with(|o| !o.borrow().is_empty())
}

fn state<'a>(hwnd: HWND) -> Option<&'a mut State> {
    // SAFETY: GWLP_USERDATA holds the State this dialog owns until WM_NCDESTROY.
    let p = unsafe { GetWindowLongPtrW(hwnd, GWLP_USERDATA) } as *mut State;
    // SAFETY: as above; the UI thread is the only one touching it.
    (!p.is_null()).then(|| unsafe { &mut *p })
}

fn values(hwnd: HWND, form: &Form) -> Values {
    let mut v = Values::default();
    for f in &form.fields {
        // SAFETY: controls of a live dialog, read on its own thread.
        unsafe {
            match f {
                Field::Input { id, .. } => {
                    let mut buf = vec![0u16; 4096];
                    let n = GetDlgItemTextW(hwnd, *id as i32, &mut buf) as usize;
                    v.texts.insert(*id, String::from_utf16_lossy(&buf[..n]));
                }
                Field::Choice { id, .. } => {
                    let i = SendDlgItemMessageW(hwnd, *id as i32, CB_GETCURSEL, WPARAM(0), LPARAM(0)).0;
                    v.selected.insert(*id, i.max(0) as usize);
                }
                Field::Check { id, .. } => {
                    let c = SendDlgItemMessageW(hwnd, *id as i32, BM_GETCHECK, WPARAM(0), LPARAM(0)).0;
                    v.checked.insert(*id, c as usize == BST_CHECKED);
                }
                _ => {}
            }
        }
    }
    v
}

fn init(hwnd: HWND, s: &State) {
    for f in &s.form.fields {
        // SAFETY: controls of the dialog being initialised; strings outlive the calls.
        unsafe {
            match f {
                Field::Input { id, value, .. } => set_text(hwnd, *id, value),
                Field::Choice {
                    id, options, selected, ..
                } => {
                    for o in options {
                        let w = HSTRING::from(o.as_str());
                        SendDlgItemMessageW(hwnd, *id as i32, CB_ADDSTRING, WPARAM(0), LPARAM(w.as_ptr() as isize));
                    }
                    SendDlgItemMessageW(hwnd, *id as i32, CB_SETCURSEL, WPARAM(*selected), LPARAM(0));
                }
                Field::Check { id, checked, .. } => {
                    let c = if *checked { BST_CHECKED } else { 0 };
                    SendDlgItemMessageW(hwnd, *id as i32, BM_SETCHECK, WPARAM(c), LPARAM(0));
                }
                _ => {}
            }
        }
    }
    if s.remaining.is_some() {
        // SAFETY: a timer on this dialog, killed when it closes.
        unsafe { SetTimer(Some(hwnd), COUNTDOWN_TIMER, 1000, None) };
        show_countdown(hwnd, s);
    }
}

fn show_countdown(hwnd: HWND, s: &State) {
    if let (Some(n), Some(id)) = (s.remaining, s.status_id) {
        set_text(hwnd, id, &format!("No answer in {n} s means no."));
    }
}

/// A button, Esc, the close box or the countdown: ask the handler, then close if it says so.
fn press(hwnd: HWND, id: u16) {
    let Some(s) = state(hwnd) else { return };
    let v = values(hwnd, &s.form);
    let action = (s.handler)(&Ctx { hwnd }, id, &v);
    if matches!(action, Action::Close) || id == IDCANCEL || id == TIMED_OUT {
        // SAFETY: this dialog, on its own thread; the state is freed in WM_NCDESTROY.
        let _ = unsafe { DestroyWindow(hwnd) };
    }
}

unsafe extern "system" fn dialog_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> isize {
    match msg {
        WM_INITDIALOG => {
            // SAFETY: lparam is the State pointer from `open`.
            unsafe { SetWindowLongPtrW(hwnd, GWLP_USERDATA, lparam.0) };
            if let Some(s) = state(hwnd) {
                init(hwnd, s);
            }
            1 // focus goes to the first control that takes it
        }
        WM_COMMAND => {
            let id = (wparam.0 & 0xFFFF) as u16;
            let code = ((wparam.0 >> 16) & 0xFFFF) as u32;
            let is_button = state(hwnd).is_some_and(|s| s.form.buttons.iter().any(|b| b.id == id));
            if code == BN_CLICKED && (is_button || id == IDCANCEL) {
                press(hwnd, id);
                return 1;
            }
            0
        }
        WM_CLOSE => {
            press(hwnd, IDCANCEL);
            1
        }
        WM_TIMER if wparam.0 == COUNTDOWN_TIMER => {
            let done = match state(hwnd) {
                Some(s) => {
                    s.remaining = s.remaining.map(|n| n.saturating_sub(1));
                    show_countdown(hwnd, s);
                    s.remaining == Some(0)
                }
                None => false,
            };
            if done {
                press(hwnd, TIMED_OUT);
            }
            1
        }
        WM_DISMISS => {
            // SAFETY: this dialog, on its own thread.
            let _ = unsafe { DestroyWindow(hwnd) };
            1
        }
        WM_NCDESTROY => {
            // SAFETY: the timer may not exist; the State pointer is taken once.
            unsafe {
                let _ = KillTimer(Some(hwnd), COUNTDOWN_TIMER);
                let p = SetWindowLongPtrW(hwnd, GWLP_USERDATA, 0) as *mut State;
                if !p.is_null() {
                    drop(Box::from_raw(p));
                }
            }
            OPEN.with(|o| o.borrow_mut().retain(|h| *h != hwnd.0 as isize));
            0
        }
        _ => 0,
    }
}
