//! The tray app, `freefall-app`: Freefall in the notification area, as the
//! macOS app is in the menu bar. Hold Ctrl+Space to talk, or click the icon
//! to type; the pill at the bottom of the screen says what it does, a risky
//! step waits for "Allow", and Esc twice stops everything.
//!
//! The UI thread owns the windows (tray icon, overlay, forms). The session
//! thread starts the brain, connects, and runs `run_app`; the two talk only
//! through channels (`Request` down, `Note` up, with a posted WM_NOTE so the
//! UI wakes). Nothing is shared before setup has named who receives the
//! screen and the user agreed. Updates run on their own threads the same way
//! (WM_DONE), and only after the user asked.

use std::cell::RefCell;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex, OnceLock};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use freefall_client_core::app::{AppHooks, Note, Request, run_app};
use freefall_client_core::auth;
use freefall_client_core::protocol::Mode;
use freefall_client_core::runner::{self, VoiceHooks};
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::session::OwnerToken;
use freefall_client_core::transport::WsTransport;
use freefall_client_core::voice::Speaker;
use freefall_client_core::{Client, ClientConfig};

use windows::Win32::Foundation::{ERROR_ALREADY_EXISTS, GetLastError, HWND, LPARAM, LRESULT, WPARAM};
use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, CoInitializeEx};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::System::Recovery::{
    RESTART_NO_CRASH, RESTART_NO_HANG, RESTART_NO_REBOOT, RegisterApplicationRestart,
};
use windows::Win32::System::Threading::CreateMutexW;
use windows::Win32::UI::HiDpi::{DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, SetProcessDpiAwarenessContext};
use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, FindWindowW, GetMessageW, KillTimer, MSG,
    PostMessageW, PostQuitMessage, RegisterClassW, RegisterWindowMessageW, SW_SHOWNORMAL, SetForegroundWindow,
    SetTimer, TranslateMessage, WINDOW_EX_STYLE, WM_APP, WM_CONTEXTMENU, WM_DESTROY, WM_ENDSESSION, WM_LBUTTONUP,
    WM_QUERYENDSESSION, WM_RBUTTONUP, WM_TIMER, WNDCLASSW, WS_POPUP,
};
use windows::core::{HSTRING, PCWSTR, w};

use crate::CLIENT_NAME;
use crate::app_menu::{self, MenuState, cmd};
use crate::app_model::{self, PROVIDERS, Settings, brain_key_envs, provider_of};
use crate::app_update::{self, Check, Downloaded};
use crate::brain_launch::{self, BrainSettings, Python, Started, Supervisor};
use crate::forms::{self, Form, IDCANCEL};
use crate::key_check::{self, Verdict};
use crate::overlay_model::{Overlay, State};
use crate::win::forms::{self as winforms, Action};
use crate::win::overlay::OverlayWindow;
use crate::win::tray::{Look, Tray, WM_DONE, WM_NOTE, WM_TRAY, show_menu};
use crate::win::{credentials, keycheck, monitor::Monitor, startup, update as updates};

const CLASS: PCWSTR = w!("FreefallApp");
const MUTEX: PCWSTR = w!("Local\\Freefall.App");
/// Another start of the app: open the ask box (or setup) here instead.
const WM_SHOW: u32 = WM_APP + 4;
const TICK: usize = 1;
/// NOTIFYICON_VERSION_4 left click and keyboard select.
const NIN_SELECT: u32 = 0x0400;
const NIN_KEYSELECT: u32 = 0x0401;

/// Control and button ids of the app's forms.
mod id {
    pub const OK: u16 = 1;
    pub const PROVIDER: u16 = 100;
    pub const MODEL: u16 = 101;
    pub const KEY: u16 = 102;
    pub const OPENAI: u16 = 103;
    pub const STATUS: u16 = 104;
    pub const TASK: u16 = 110;
    pub const WORD: u16 = 120;
    pub const APP: u16 = 130;
    pub const SECONDS: u16 = 140;
    pub const LANGUAGE: u16 = 141;
    pub const START_BRAIN: u16 = 142;
    pub const BRAIN_URL: u16 = 143;
    pub const SPEAK: u16 = 150;
    pub const LOGIN: u16 = 151;
    pub const PUSH_TO_TALK: u16 = 152;
    pub const CHECK: u16 = 200;
    pub const SAVE: u16 = 201;
    pub const ALLOW: u16 = crate::forms::ALLOW;
    pub const AGREE: u16 = 204;
    pub const ASK: u16 = 205;
    pub const INSTALL: u16 = 206;
    pub const NOTES: u16 = 207;
    pub const RELEASES: u16 = 208;
}

/// Finished background work, posted back with WM_DONE.
enum Done {
    /// The keys were checked with their companies.
    Checked(ModelChoice, Vec<(&'static str, Option<Verdict>)>),
    /// What an update check found, for the "checking" form.
    UpdateFound(isize, Python, Check),
    /// Download progress in percent, for the update form.
    UpdateProgress(isize, u8),
    /// The verified installer, or why there is none.
    UpdateReady(isize, Result<Downloaded, String>),
}

/// What the model form asked for.
#[derive(Clone)]
struct ModelChoice {
    form: isize,
    first_run: bool,
    provider: usize,
    model: String,
    /// (variable, key) for keys typed in now; empty boxes keep the stored ones.
    keys: Vec<(&'static str, String)>,
}

struct Ui {
    hwnd: HWND,
    tray: Tray,
    overlay: Option<OverlayWindow>,
    model: Overlay,
    settings: Arc<Mutex<Settings>>,
    settings_path: PathBuf,
    log_path: PathBuf,
    requests: Sender<Request>,
    requests_rx: Option<Receiver<Request>>,
    notes: Receiver<Note>,
    notes_tx: Sender<Note>,
    done: Receiver<Done>,
    done_tx: Sender<Done>,
    session: Option<JoinHandle<()>>,
    status: String,
    connected: bool,
    offline: bool,
    openai_key: bool,
    /// Open confirmation forms: (confirm id, form).
    confirms: Vec<(String, isize)>,
    /// The one open form of each kind: ask, model, other.
    ask: Option<isize>,
    setup: Option<isize>,
    checking: bool,
    /// The one open updates form, and whether a download runs for it.
    updates: Option<isize>,
    updating: bool,
    updates_dir: PathBuf,
    timer: bool,
    taskbar_created: u32,
}

/// The app's own log, next to the brain's (`app.log`): what happened, for
/// support. Never a key, the owner token, or what the user said or typed.
static LOG: OnceLock<Mutex<std::fs::File>> = OnceLock::new();
static STARTED: OnceLock<Instant> = OnceLock::new();

fn open_app_log(path: &Path) {
    STARTED.get_or_init(Instant::now);
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    if let Ok(f) = std::fs::File::create(path) {
        let _ = LOG.set(Mutex::new(f));
    }
}

fn app_log(line: &str) {
    let t = STARTED.get().map(|s| s.elapsed().as_secs_f64()).unwrap_or(0.0);
    if let Some(Ok(mut f)) = LOG.get().map(|m| m.lock()) {
        let _ = writeln!(f, "{t:9.3} {line}");
    }
}

/// A note as the log says it: kinds and states, not the user's words.
fn describe(n: &Note) -> String {
    match n {
        Note::Say(t) => format!("say ({} words)", t.split_whitespace().count()),
        Note::Task { state, .. } => format!("task {state}"),
        Note::Label { label, .. } => format!("label {label}"),
        Note::Confirm(r) => format!("confirm asked ({} s)", r.countdown_s),
        Note::Error { code, message } => format!("error {code}: {message}"),
        other => format!("{other:?}"),
    }
}

thread_local! {
    static UI: RefCell<Option<Ui>> = const { RefCell::new(None) };
}

/// Run `f` on the UI state. None when there is none yet, or (re-entered
/// from a modal loop) it is in use: nothing here holds it across one.
fn with_ui<R>(f: impl FnOnce(&mut Ui) -> R) -> Option<R> {
    UI.with(|u| u.try_borrow_mut().ok().and_then(|mut u| u.as_mut().map(f)))
}

fn settings() -> Settings {
    with_ui(|ui| ui.settings.lock().map(|s| s.clone()).unwrap_or_default()).unwrap_or_default()
}

/// Change the settings, save them, and say what went wrong if anything.
fn update(f: impl FnOnce(&mut Settings)) -> Result<(), String> {
    with_ui(|ui| {
        let mut s = ui.settings.lock().map_err(|_| "settings are unavailable".to_string())?;
        f(&mut s);
        s.save(&ui.settings_path)
    })
    .unwrap_or_else(|| Err("the app is busy".into()))
}

fn send(r: Request) {
    with_ui(|ui| {
        let _ = ui.requests.send(r);
    });
}

fn hwnd_of(h: isize) -> HWND {
    HWND(h as *mut _)
}

fn mode_name(m: Mode) -> &'static str {
    match m {
        Mode::DryRun => "Dry run",
        Mode::Background => "Background",
        Mode::Guide => "Guide",
        Mode::Drive => "Drive",
    }
}

/// The app's entry point: 0 when it quit normally.
///
/// `--forget-sign-in` only removes the start-at-sign-in entry and exits (the
/// installer runs it when Freefall is removed). Other arguments (`--at-sign-in`,
/// `--restarted`) start the app as usual.
pub fn main() -> i32 {
    if std::env::args().skip(1).any(|a| a == "--forget-sign-in") {
        return match startup::set(false) {
            Ok(()) => 0,
            Err(e) => {
                eprintln!("freefall-app: {e}");
                1
            }
        };
    }
    match run() {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("freefall-app: {e}");
            1
        }
    }
}

fn run() -> Result<(), String> {
    // SAFETY: process-wide settings before any window; this thread is the
    // UI's single-threaded apartment (ShellExecute wants one).
    unsafe {
        let _ = SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let _ = CoInitializeEx(None, COINIT_APARTMENTTHREADED);
    }
    // One app per user session: a second start brings the first one forward.
    // SAFETY: a named mutex held for the life of the process.
    let _mutex = unsafe { CreateMutexW(None, true, MUTEX) }.map_err(|e| e.to_string())?;
    // SAFETY: reads this thread's last error, set by CreateMutexW.
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        // SAFETY: a window lookup and a posted message.
        unsafe {
            if let Ok(other) = FindWindowW(CLASS, PCWSTR::null()) {
                let _ = PostMessageW(Some(other), WM_SHOW, WPARAM(0), LPARAM(0));
            }
        }
        return Ok(());
    }

    let appdata = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .ok_or("APPDATA is not set")?;
    let local = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .ok_or("LOCALAPPDATA is not set")?;
    let settings_path = app_model::settings_path(&appdata);
    let log_path = app_model::brain_log_path(&local);
    let updates_dir = app_model::updates_dir(&local);
    open_app_log(&log_path.with_file_name("app.log"));
    app_log(&format!("freefall-app {} started", env!("CARGO_PKG_VERSION")));
    let s = Settings::load(&settings_path);

    // SAFETY: a window class and a hidden top-level window (a message-only
    // window would miss TaskbarCreated, sent when Explorer restarts).
    let hwnd = unsafe {
        let module = GetModuleHandleW(None).map_err(|e| e.to_string())?;
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wnd_proc),
            hInstance: module.into(),
            lpszClassName: CLASS,
            ..Default::default()
        };
        RegisterClassW(&wc);
        CreateWindowExW(
            WINDOW_EX_STYLE(0),
            CLASS,
            w!("JARVIS"),
            WS_POPUP,
            0,
            0,
            0,
            0,
            None,
            None,
            Some(module.into()),
            None,
        )
        .map_err(|e| format!("could not make the app's window: {e}"))?
    };
    // An installer that closes the app (Restart Manager) starts it again
    // afterwards; a crash, a hang or a reboot does not.
    // SAFETY: a static command line, copied by Windows.
    let _ = unsafe {
        RegisterApplicationRestart(
            w!("--restarted"),
            RESTART_NO_CRASH | RESTART_NO_HANG | RESTART_NO_REBOOT,
        )
    };
    // SAFETY: registers (or looks up) a system-wide message id.
    let taskbar_created = unsafe { RegisterWindowMessageW(w!("TaskbarCreated")) };
    let tray = Tray::new(hwnd)?;
    let overlay = OverlayWindow::new()
        .map_err(|e| eprintln!("freefall-app: no on-screen pill: {e}"))
        .ok();
    let (requests, requests_rx) = channel();
    let (notes_tx, notes) = channel();
    let (done_tx, done) = channel();
    let openai_key = matches!(credentials::load("OPENAI_API_KEY"), Ok(Some(_)));
    let ready = s.onboarded;
    UI.with(|u| {
        *u.borrow_mut() = Some(Ui {
            hwnd,
            tray,
            overlay,
            model: Overlay::default(),
            settings: Arc::new(Mutex::new(s)),
            settings_path,
            log_path,
            requests,
            requests_rx: Some(requests_rx),
            notes,
            notes_tx,
            done,
            done_tx,
            session: None,
            status: "Not connected".into(),
            connected: false,
            offline: false,
            openai_key,
            confirms: Vec::new(),
            ask: None,
            setup: None,
            checking: false,
            updates: None,
            updating: false,
            updates_dir,
            timer: false,
            taskbar_created,
        })
    });
    refresh_tray();
    if ready {
        start_session();
    } else {
        model_form(true);
    }

    let mut msg = MSG::default();
    // SAFETY: the thread's message loop.
    unsafe {
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            if !winforms::is_dialog_message(&msg) {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    }
    shutdown();
    Ok(())
}

/// Quit: the session lets go of everything and stops the brain it started.
/// Once; later calls find nothing to do.
fn shutdown() {
    let ui = UI.with(|u| u.try_borrow_mut().ok().and_then(|mut u| u.take()));
    if let Some(ui) = ui {
        app_log("quit: asked");
        let _ = ui.requests.send(Request::Quit);
        let Ui { session, tray, .. } = ui;
        drop(tray); // the icon goes at once
        if let Some(t) = session {
            let _ = t.join();
        }
        app_log("quit: done");
    }
}

unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
    match msg {
        WM_TRAY => {
            let event = (lparam.0 & 0xFFFF) as u32;
            match event {
                NIN_SELECT | NIN_KEYSELECT | WM_LBUTTONUP => open_main(),
                WM_CONTEXTMENU | WM_RBUTTONUP => menu(hwnd),
                _ => {}
            }
            LRESULT(0)
        }
        WM_NOTE => {
            on_notes(hwnd);
            LRESULT(0)
        }
        WM_DONE => {
            on_done();
            LRESULT(0)
        }
        WM_SHOW => {
            open_main();
            LRESULT(0)
        }
        // Windows signs out or shuts down, or an installer (Restart Manager)
        // needs the app's files: say yes, then let go of everything before
        // Windows ends the process.
        WM_QUERYENDSESSION => LRESULT(1),
        WM_ENDSESSION => {
            if wparam.0 != 0 {
                shutdown();
                // SAFETY: our own window; WM_DESTROY ends the message loop.
                let _ = unsafe { DestroyWindow(hwnd) };
            }
            LRESULT(0)
        }
        WM_TIMER if wparam.0 == TICK => {
            tick();
            LRESULT(0)
        }
        WM_DESTROY => {
            // SAFETY: ends this thread's message loop.
            unsafe { PostQuitMessage(0) };
            LRESULT(0)
        }
        _ => {
            if with_ui(|ui| msg == ui.taskbar_created && msg != 0) == Some(true) {
                with_ui(|ui| ui.tray.add());
                return LRESULT(0);
            }
            // SAFETY: the default handling for our own window.
            unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
        }
    }
}

// ---- the session thread ----------------------------------------------------

fn start_session() {
    let started = with_ui(|ui| {
        if ui.session.is_some() {
            let _ = ui.requests.send(Request::Reconnect);
            return true;
        }
        let Some(requests) = ui.requests_rx.take() else {
            return true;
        };
        let notes = ui.notes_tx.clone();
        let hwnd = ui.hwnd.0 as isize;
        let settings = ui.settings.clone();
        let log = ui.log_path.clone();
        let t = std::thread::Builder::new()
            .name("freefall-session".into())
            .spawn(move || session(hwnd, settings, log, requests, notes));
        match t {
            Ok(t) => {
                ui.session = Some(t);
                true
            }
            Err(_) => false,
        }
    });
    if started == Some(false) {
        set_status("Could not start the session thread");
    }
}

fn session(
    hwnd: isize,
    settings: Arc<Mutex<Settings>>,
    log: PathBuf,
    requests: Receiver<Request>,
    notes: Sender<Note>,
) {
    let post = move |n: Note| {
        app_log(&describe(&n));
        if notes.send(n).is_ok() {
            // SAFETY: wakes the UI thread; harmless if its window is gone.
            let _ = unsafe { PostMessageW(Some(hwnd_of(hwnd)), WM_NOTE, WPARAM(0), LPARAM(0)) };
        }
    };
    if let Err(e) = super::init() {
        post(Note::Unreachable(e));
        while !matches!(requests.recv(), Ok(Request::Quit) | Err(_)) {}
        return;
    }
    let mut monitor = match Monitor::start() {
        Ok(m) => m,
        Err(e) => {
            post(Note::Unreachable(format!(
                "could not watch the keyboard for Esc twice: {e}"
            )));
            while !matches!(requests.recv(), Ok(Request::Quit) | Err(_)) {}
            return;
        }
    };
    // Off, Ctrl+Space is never watched and the wake word does the talking.
    let push_to_talk = settings.lock().map(|s| s.push_to_talk).unwrap_or(true);
    let mic = match push_to_talk
        .then(|| monitor.listen_for_talk().and_then(|_| super::mic::WinMic::open()))
        .transpose()
    {
        Ok(m) => m,
        Err(e) => {
            post(Note::Error {
                code: "no_voice".into(),
                message: format!("Voice is off: {e}"),
            });
            None
        }
    };
    let speaker: Option<Box<dyn Speaker>> = super::speech::WinSpeech::open()
        .ok()
        .map(|s| Box::new(s) as Box<dyn Speaker>);
    let speak = settings.lock().map(|s| s.speak_replies).unwrap_or(false);
    let monitor = Rc::new(monitor);
    let talk = Rc::clone(&monitor);
    let mut sup = Supervisor::new(log);
    let connect_now = Box::new(move || connect(&settings, &mut sup, &monitor));
    let mut hooks = AppHooks::new(connect_now);
    hooks.voice = mic.map(|mic| VoiceHooks {
        talk: Box::new(move || talk.drain_talk()),
        mic: Box::new(mic),
    });
    hooks.speaker = speaker;
    hooks.speak_replies = speak;
    app_log("session: started");
    run_app(hooks, &requests, post);
    app_log("session: ended, letting go of the brain, keyboard hooks and microphone");
}

/// Start the brain if this app runs it, then connect a session with the
/// current settings. Called for every new session.
/// The Python that runs the brain: the installer's, FREEFALL_PYTHON, or a
/// source checkout's .venv.
fn brain_python() -> Result<Python, String> {
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(Path::to_path_buf))
        .unwrap_or_default();
    let env_python = std::env::var("FREEFALL_PYTHON").ok();
    brain_launch::find_python(&exe_dir, env_python.as_deref(), |p| p.exists())
        .ok_or_else(|| "Python for the brain was not found: reinstall JARVIS, or set FREEFALL_PYTHON".to_string())
}

fn connect(
    settings: &Mutex<Settings>,
    sup: &mut Supervisor,
    monitor: &Rc<Monitor>,
) -> Result<Client<WsTransport>, String> {
    let s = settings.lock().map_err(|_| "settings are unavailable")?.clone();
    let openai = credentials::load("OPENAI_API_KEY")?.is_some();
    let recipients = s.recipients(openai);
    if !s.onboarded || !s.consent_covers(&recipients) {
        return Err(format!(
            "waiting for you to agree to share with {} (tray menu: Run setup again)",
            app_model::list(&recipients)
        ));
    }
    // Before the brain starts: the app must be open for Private mode.
    let target = s.private_app.as_deref().map(super::find_target).transpose()?;
    let port = s
        .brain_port()
        .ok_or("the brain's address must be on this PC: ws://127.0.0.1:PORT/v1/session")?;
    let mut token = None;
    if s.start_brain {
        let python = brain_python()?;
        let mut keys = Vec::new();
        for env in brain_key_envs(&s.provider) {
            if let Some(v) = credentials::load(env)? {
                keys.push((env, v));
            }
        }
        let t = match sup.owner_token() {
            Some(t) => t.to_string(),
            None => auth::new_nonce()?,
        };
        let want = brain_launch::launch(
            &python,
            port,
            &BrainSettings {
                provider: Some(s.provider.clone()),
                stt: s.stt.clone(),
                stt_language: s.stt_language.clone(),
            },
            &keys,
            &t,
        );
        let mut secrets: Vec<&str> = keys.iter().map(|(_, v)| v.as_str()).collect();
        secrets.push(&t);
        if sup.ensure(port, &want, &secrets)? != Started::External {
            token = Some(t);
        }
    }
    let mut cfg = ClientConfig::new(CLIENT_NAME);
    cfg.mode = s.mode();
    cfg.drive_consent = cfg.mode == Mode::Drive && s.drive_consent;
    cfg.confirm = ConfirmPolicy::Ask;
    cfg.owner_token = token.map(OwnerToken);
    let backends = super::backends(target, cfg.mode == Mode::Background)?;
    if let (Some(name), Some(t)) = (&s.private_app, target) {
        cfg.scope = runner::private_scope(cfg.platform.as_deref(), &backends, t, name)?;
    }
    let drive = cfg.mode == Mode::Drive;
    let transport = WsTransport::connect(&s.brain_url, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, transport, backends);
    let m = Rc::clone(monitor);
    c.set_user_monitor(Box::new(move || m.drain()));
    c.start(Duration::from_secs(5)).map_err(|e| {
        if drive {
            format!(
                "{e}: the brain did not allow Drive mode (one JARVIS did not start allows it only in its own config)"
            )
        } else {
            e
        }
    })?;
    Ok(c)
}

// ---- notes from the session ------------------------------------------------

fn set_status(text: &str) {
    with_ui(|ui| ui.status = text.to_string());
    refresh_tray();
}

fn on_notes(hwnd: HWND) {
    let Some(notes) = with_ui(|ui| ui.notes.try_iter().collect::<Vec<Note>>()) else {
        // In use further up this thread's stack: the notes wait in their
        // channel; look again once that is done.
        // SAFETY: a message to our own window.
        let _ = unsafe { PostMessageW(Some(hwnd), WM_NOTE, WPARAM(0), LPARAM(0)) };
        return;
    };
    for n in notes {
        on_note(n);
    }
    refresh_tray();
    redraw();
}

fn on_note(n: Note) {
    let now = Instant::now();
    with_ui(|ui| {
        ui.model.on_note(&n, now);
        let push_to_talk = ui.settings.lock().map(|s| s.push_to_talk).unwrap_or(true);
        if let Some(s) = app_menu::status(&n, push_to_talk) {
            ui.status = s;
        }
        match &n {
            Note::Ready => {
                ui.connected = true;
                ui.offline = false;
            }
            Note::Lost { .. } => ui.connected = false,
            Note::Unreachable(_) => {
                ui.connected = false;
                ui.offline = true;
            }
            _ => {}
        }
    });
    match n {
        Note::Confirm(r) => confirm_form(r),
        Note::ConfirmClosed(id) => {
            let form = with_ui(|ui| {
                let i = ui.confirms.iter().position(|(c, _)| *c == id)?;
                Some(ui.confirms.remove(i).1)
            })
            .flatten();
            if let Some(f) = form {
                winforms::dismiss(hwnd_of(f));
            }
        }
        _ => {}
    }
}

fn busy(state: &State) -> bool {
    matches!(
        state,
        State::Listening | State::Thinking | State::Working(_) | State::Waiting
    )
}

fn refresh_tray() {
    with_ui(|ui| {
        let s = ui.settings.lock().map(|s| s.clone()).unwrap_or_default();
        let look = if !ui.connected {
            Look::Offline
        } else if busy(ui.model.state()) {
            Look::Active
        } else {
            Look::Idle
        };
        let tip = if s.onboarded {
            app_model::tray_tip(&s.recipients(ui.openai_key), ui.connected, s.push_to_talk)
        } else {
            "JARVIS: not set up yet. Click to set it up.".into()
        };
        ui.tray.set(look, &tip);
    });
}

/// Put the pill and bubble on screen, and keep the clock running while they show.
fn redraw() {
    with_ui(|ui| {
        if let Some(o) = &ui.overlay {
            o.show(ui.model.pill().as_ref(), ui.model.bubble());
        }
        let want = ui.model.visible();
        if want != ui.timer {
            ui.timer = want;
            // SAFETY: a timer on our own window.
            unsafe {
                if want {
                    SetTimer(Some(ui.hwnd), TICK, 250, None);
                } else {
                    let _ = KillTimer(Some(ui.hwnd), TICK);
                }
            }
        }
    });
}

fn tick() {
    if with_ui(|ui| ui.model.tick(Instant::now())) == Some(true) {
        redraw();
        refresh_tray();
    }
}

// ---- the tray menu ---------------------------------------------------------

/// Left click: the ask box, or setup when it is not done.
fn open_main() {
    if settings().onboarded {
        ask_form();
    } else {
        model_form(true);
    }
}

fn menu(hwnd: HWND) {
    let Some(items) = with_ui(|ui| {
        let s = ui.settings.lock().map(|s| s.clone()).unwrap_or_default();
        app_menu::menu(&MenuState {
            status: ui.status.clone(),
            connected: ui.connected,
            offline: ui.offline || ui.session.is_none(),
            busy: busy(ui.model.state()),
            mode: s.mode(),
            scripted: provider_of(&s.provider).is_some_and(|p| p.scripted()),
            speak: s.speak_replies,
            private_app: s.private_app.clone(),
            start_at_login: startup::enabled(),
            onboarded: s.onboarded,
            push_to_talk: s.push_to_talk,
        })
    }) else {
        return;
    };
    // Not inside `with_ui`: the menu's own message loop runs the app meanwhile.
    if let Some(c) = show_menu(hwnd, &items) {
        command(hwnd, c);
    }
}

fn command(hwnd: HWND, c: u32) {
    match c {
        cmd::ASK => ask_form(),
        cmd::STOP => send(Request::Stop),
        cmd::RECONNECT => start_session(),
        cmd::SPEAK => {
            let on = !settings().speak_replies;
            report(update(|s| s.speak_replies = on));
            send(Request::SpeakReplies(on));
        }
        cmd::PRIVATE => private_form(),
        cmd::KEYS => model_form(false),
        cmd::SETTINGS => settings_form(),
        cmd::LOG => open_log(),
        cmd::UPDATES => check_updates(),
        cmd::LOGIN => report(startup::set(!startup::enabled())),
        cmd::SETUP => model_form(true),
        cmd::QUIT => {
            // SAFETY: our own window; WM_DESTROY ends the message loop.
            let _ = unsafe { DestroyWindow(hwnd) };
        }
        c => {
            if let Some(m) = app_menu::mode_of(c) {
                set_mode(m);
            }
        }
    }
}

fn report(r: Result<(), String>) {
    if let Err(e) = r {
        set_status(&e);
    }
}

fn set_mode(m: Mode) {
    if m == Mode::Drive && !settings().drive_consent {
        drive_form();
        return;
    }
    report(update(|s| s.mode = m));
    send(Request::Reconnect);
}

fn open_log() {
    let path = with_ui(|ui| ui.log_path.clone()).unwrap_or_default();
    // No log yet: open its folder instead.
    let target = if path.exists() {
        path
    } else {
        let dir = path.parent().map(Path::to_path_buf).unwrap_or_default();
        let _ = std::fs::create_dir_all(&dir);
        dir
    };
    shell_open(target.as_os_str());
}

/// Open a file, a folder or a web page with its usual app.
fn shell_open(target: &std::ffi::OsStr) {
    // SAFETY: ShellExecute with an "open" verb and no parameters.
    unsafe {
        ShellExecuteW(
            None,
            w!("open"),
            &HSTRING::from(target),
            PCWSTR::null(),
            PCWSTR::null(),
            SW_SHOWNORMAL,
        );
    }
}

fn post_done(tx: &Sender<Done>, hwnd: isize, d: Done) {
    if tx.send(d).is_ok() {
        // SAFETY: wakes the UI thread; harmless if its window is gone.
        let _ = unsafe { PostMessageW(Some(hwnd_of(hwnd)), WM_DONE, WPARAM(0), LPARAM(0)) };
    }
}

// ---- updates ---------------------------------------------------------------

/// "Check for updates": one question to GitHub through the brain, on its
/// own thread, while a small form says so. Closing it drops the answer.
fn check_updates() {
    if raise(with_ui(|ui| ui.updates).flatten()) {
        return;
    }
    let python = match brain_python() {
        Ok(p) => p,
        Err(e) => return set_status(&e),
    };
    let form = Form::new("JARVIS updates")
        .text("Asking GitHub whether a newer JARVIS is out\u{2026}")
        .button(IDCANCEL, "Cancel");
    let h = match winforms::open(
        form,
        Box::new(|_, _, _| {
            with_ui(|ui| ui.updates = None);
            Action::Close
        }),
    ) {
        Ok(h) => h.0 as isize,
        Err(e) => return set_status(&e),
    };
    let Some((tx, hwnd)) = with_ui(|ui| {
        ui.updates = Some(h);
        (ui.done_tx.clone(), ui.hwnd.0 as isize)
    }) else {
        return;
    };
    app_log("update: check asked");
    std::thread::spawn(move || {
        let found = updates::check(&python);
        post_done(&tx, hwnd, Done::UpdateFound(h, python, found));
    });
}

fn open_updates_form(form: Form, handler: winforms::Handler) {
    match winforms::open(form, handler) {
        Ok(h) => {
            with_ui(|ui| ui.updates = Some(h.0 as isize));
        }
        Err(e) => set_status(&e),
    }
}

/// What the check found: an offer to install, or a plain answer.
fn update_answer(python: Python, found: Check) {
    let mut links: Vec<(u16, String)> = Vec::new();
    let form = match found {
        Check::Available {
            current,
            version,
            notes_url,
            size,
        } => return update_form(python, &current, &version, notes_url, size),
        Check::UpToDate(message) => Form::new("JARVIS updates").text(&message).button(forms::IDOK, "OK"),
        Check::Unavailable { message, releases_url } => {
            let mut f = Form::new("JARVIS updates").text(&message);
            if let Some(u) = releases_url {
                f = f.button(id::RELEASES, "Open the releases page");
                links.push((id::RELEASES, u));
            }
            f.button(IDCANCEL, "Close")
        }
    };
    open_updates_form(
        form,
        Box::new(move |_, button, _| {
            if let Some((_, u)) = links.iter().find(|(b, _)| *b == button) {
                shell_open(std::ffi::OsStr::new(u));
            }
            with_ui(|ui| ui.updates = None);
            Action::Close
        }),
    );
}

/// A newer release: download it, prove it, and hand it to Windows Installer.
fn update_form(python: Python, current: &str, version: &str, notes_url: Option<String>, size: u64) {
    let mut form = Form::new("JARVIS updates")
        .text(&format!("JARVIS {version} is available. You have {current}."))
        .text(&format!(
            "JARVIS downloads it from GitHub ({}) and runs it only if it matches the release's signed \
             manifest. Then JARVIS closes and the installer starts; Windows asks you to approve it as \
             administrator.",
            app_update::size_words(size)
        ))
        .status(id::STATUS, "")
        .button(id::INSTALL, "Download and install");
    if notes_url.is_some() {
        form = form.button(id::NOTES, "What's new");
    }
    form = form.button(IDCANCEL, "Not now");
    open_updates_form(
        form,
        Box::new(move |ctx, button, _| match button {
            id::INSTALL => {
                let Some((tx, hwnd, dir)) = with_ui(|ui| {
                    if ui.updating {
                        return None;
                    }
                    ui.updating = true;
                    Some((ui.done_tx.clone(), ui.hwnd.0 as isize, ui.updates_dir.clone()))
                })
                .flatten() else {
                    return Action::Stay;
                };
                ctx.set_status(id::STATUS, "Downloading\u{2026}");
                app_log("update: download asked");
                let form = ctx.hwnd().0 as isize;
                let python = python.clone();
                std::thread::spawn(move || {
                    let mut last = None;
                    let r = updates::download(&python, &dir, |p| {
                        if last != Some(p) {
                            last = Some(p);
                            post_done(&tx, hwnd, Done::UpdateProgress(form, p));
                        }
                    });
                    post_done(&tx, hwnd, Done::UpdateReady(form, r));
                });
                Action::Stay
            }
            id::NOTES => {
                if let Some(u) = &notes_url {
                    shell_open(std::ffi::OsStr::new(u));
                }
                Action::Stay
            }
            _ => {
                // A download that runs goes on; what it brings is not run.
                with_ui(|ui| ui.updates = None);
                Action::Close
            }
        }),
    );
}

// ---- forms -----------------------------------------------------------------

/// Bring an open form forward; true when there was one.
fn raise(form: Option<isize>) -> bool {
    match form {
        Some(f) if winforms::is_open(hwnd_of(f)) => {
            // SAFETY: a form of ours.
            let _ = unsafe { SetForegroundWindow(hwnd_of(f)) };
            true
        }
        _ => false,
    }
}

fn ask_form() {
    if raise(with_ui(|ui| ui.ask).flatten()) {
        return;
    }
    let s = settings();
    let form = Form::new("Ask JARVIS")
        .text(&format!(
            "Mode: {}. {} and say it instead.",
            mode_name(s.mode()),
            app_model::talk_hint(s.push_to_talk).trim_end_matches(" to talk")
        ))
        .input(id::TASK, "What should JARVIS do?", "", false)
        .button(id::ASK, "Ask")
        .button(IDCANCEL, "Cancel");
    let opened = winforms::open(
        form,
        Box::new(|_, button, v| {
            if button == id::ASK {
                let text = v.text(id::TASK).trim().to_string();
                if text.is_empty() {
                    return Action::Stay;
                }
                send(Request::Text(text));
            }
            Action::Close
        }),
    );
    match opened {
        Ok(h) => {
            with_ui(|ui| ui.ask = Some(h.0 as isize));
        }
        Err(e) => set_status(&e),
    }
}

fn confirm_form(r: freefall_client_core::protocol::ConfirmRequest) {
    let seconds = forms::confirm_seconds(r.countdown_s, settings().confirm_seconds);
    let form = forms::confirm_form(&r.summary, seconds);
    let confirm_id = r.confirm_id.clone();
    let opened = winforms::open(
        form,
        Box::new(move |_, button, _| {
            // Don't allow, Esc, the close box and the countdown are all no.
            let approved = button == forms::ALLOW;
            let id = confirm_id.clone();
            with_ui(|ui| ui.confirms.retain(|(c, _)| *c != id));
            send(Request::Confirm { id, approved });
            Action::Close
        }),
    );
    match opened {
        Ok(h) => {
            with_ui(|ui| ui.confirms.push((r.confirm_id, h.0 as isize)));
        }
        // No form, no yes: the session hears no at once.
        Err(_) => send(Request::Confirm {
            id: r.confirm_id,
            approved: false,
        }),
    }
}

fn drive_form() {
    let form = Form::new("Allow Drive mode?")
        .text(
            "In Drive mode JARVIS moves your mouse and types on your keyboard, in any app on your screen. \
             A risky step (sending, deleting, paying) still waits for your OK. Clicking, scrolling or typing \
             yourself takes over; Esc twice stops everything.",
        )
        .input(id::WORD, "Type drive to allow it", "", false)
        .status(id::STATUS, "")
        .button(id::ALLOW, "Allow Drive mode")
        .button(IDCANCEL, "Cancel");
    let r = winforms::open(
        form,
        Box::new(|ctx, button, v| {
            if button != id::ALLOW {
                return Action::Close;
            }
            if !v.text(id::WORD).trim().eq_ignore_ascii_case("drive") {
                ctx.set_status(id::STATUS, "Type the word drive to allow it.");
                return Action::Stay;
            }
            report(update(|s| {
                s.drive_consent = true;
                s.mode = Mode::Drive;
            }));
            send(Request::Reconnect);
            Action::Close
        }),
    );
    if let Err(e) = r {
        set_status(&e);
    }
}

/// "notepad", "Notepad.exe" -> "notepad"; None for anything that is not an
/// app's file name.
fn app_name(text: &str) -> Option<String> {
    let t = text.trim();
    let t = t.strip_suffix(".exe").or_else(|| t.strip_suffix(".EXE")).unwrap_or(t);
    let ok = !t.is_empty()
        && t.len() <= 64
        && t.chars()
            .all(|c| c.is_alphanumeric() || matches!(c, '.' | '_' | '-' | ' '));
    ok.then(|| t.to_string())
}

fn private_form() {
    let s = settings();
    let form = Form::new("What JARVIS may see")
        .text(
            "The whole screen, or only the windows of one app (Private mode). In Private mode JARVIS \
             sees nothing else: other windows are black, and it stops if the app closes.",
        )
        .input(
            id::APP,
            "App, for example notepad (empty: whole screen)",
            s.private_app.as_deref().unwrap_or(""),
            false,
        )
        .status(id::STATUS, "")
        .button(id::SAVE, "Save")
        .button(IDCANCEL, "Cancel");
    let r = winforms::open(
        form,
        Box::new(|ctx, button, v| {
            if button != id::SAVE {
                return Action::Close;
            }
            let text = v.text(id::APP);
            let app = if text.trim().is_empty() {
                None
            } else {
                match app_name(text) {
                    Some(a) => Some(a),
                    None => {
                        ctx.set_status(id::STATUS, "Type the app's file name, like notepad or msedge.");
                        return Action::Stay;
                    }
                }
            };
            report(update(|s| s.private_app = app));
            send(Request::Reconnect);
            Action::Close
        }),
    );
    if let Err(e) = r {
        set_status(&e);
    }
}

fn settings_form() {
    let s = settings();
    let form = Form::new("JARVIS settings")
        .input(
            id::SECONDS,
            "Seconds to answer before a risky step is refused (1 to 30)",
            &s.confirm_seconds.to_string(),
            false,
        )
        .input(
            id::LANGUAGE,
            "Language you speak, for speech to text (for example en or te; empty: detect)",
            s.stt_language.as_deref().unwrap_or(""),
            false,
        )
        .check(id::SPEAK, "Speak replies aloud", s.speak_replies)
        .check(
            id::PUSH_TO_TALK,
            "Hold Ctrl+Space to talk (off: say \"Jarvis\"; after JARVIS restarts)",
            s.push_to_talk,
        )
        .check(
            id::START_BRAIN,
            "Start the brain myself (uncheck to use one already running)",
            s.start_brain,
        )
        .input(id::BRAIN_URL, "Brain address", &s.brain_url, false)
        .status(id::STATUS, "")
        .button(id::SAVE, "Save")
        .button(IDCANCEL, "Cancel");
    let r = winforms::open(
        form,
        Box::new(|ctx, button, v| {
            if button != id::SAVE {
                return Action::Close;
            }
            let seconds = match v.text(id::SECONDS).trim().parse::<u32>() {
                Ok(n) if app_model::CONFIRM_SECONDS.contains(&n) => n,
                _ => {
                    ctx.set_status(id::STATUS, "Seconds: a number from 1 to 30.");
                    return Action::Stay;
                }
            };
            let language = v.text(id::LANGUAGE).trim().to_ascii_lowercase();
            if !language.is_empty()
                && !(language.len() <= 8 && language.chars().all(|c| c.is_ascii_alphabetic() || c == '-'))
            {
                ctx.set_status(id::STATUS, "Language: a short code like en, te or hi.");
                return Action::Stay;
            }
            let url = v.text(id::BRAIN_URL).trim().to_string();
            let probe = Settings {
                brain_url: url.clone(),
                ..Settings::default()
            };
            if probe.brain_port().is_none() {
                ctx.set_status(
                    id::STATUS,
                    "The brain's address must be on this PC: ws://127.0.0.1:PORT/v1/session",
                );
                return Action::Stay;
            }
            let speak = v.checked(id::SPEAK);
            let start_brain = v.checked(id::START_BRAIN);
            let push_to_talk = v.checked(id::PUSH_TO_TALK);
            report(update(|s| {
                s.confirm_seconds = seconds;
                s.push_to_talk = push_to_talk;
                s.stt_language = (!language.is_empty()).then_some(language);
                s.speak_replies = speak;
                s.start_brain = start_brain;
                s.brain_url = url;
            }));
            send(Request::SpeakReplies(speak));
            send(Request::Reconnect);
            Action::Close
        }),
    );
    if let Err(e) = r {
        set_status(&e);
    }
}

/// Setup step 1 (or "Model and keys"): which model plans, and its key.
fn model_form(first_run: bool) {
    if raise(with_ui(|ui| ui.setup).flatten()) {
        return;
    }
    let s = settings();
    let current = PROVIDERS
        .iter()
        .position(|p| Some(p) == provider_of(&s.provider))
        .unwrap_or(0);
    let model = s
        .provider
        .split_once(':')
        .map(|(_, m)| m)
        .filter(|m| *m != PROVIDERS[current].default_model)
        .unwrap_or("");
    let names: Vec<&str> = PROVIDERS.iter().map(|p| p.name).collect();
    let hints: Vec<String> = PROVIDERS
        .iter()
        .map(|p| format!("{}: {}", p.name, p.key_hint))
        .collect();
    let title = if first_run {
        "Set up JARVIS (1 of 3): the model"
    } else {
        "Model and keys"
    };
    let form = Form::new(title)
        .text(
            "Choose the model that plans what JARVIS does. Keys are kept in Windows Credential Manager \
             on this PC and given only to the brain this app starts.",
        )
        .text(&hints.join("\n"))
        .choice(id::PROVIDER, "Model", &names, current)
        .input(id::MODEL, "Model name (empty: the usual one)", model, false)
        .input(id::KEY, "API key for that model (empty: keep the saved one)", "", true)
        .input(
            id::OPENAI,
            "OpenAI key for voice and the safety check (optional; empty: keep)",
            "",
            true,
        )
        .status(id::STATUS, "")
        .button(id::CHECK, "Check and save")
        .button(id::SAVE, "Save without checking")
        .button(IDCANCEL, "Cancel");
    let r = winforms::open(
        form,
        Box::new(move |ctx, button, v| {
            if button != id::CHECK && button != id::SAVE {
                with_ui(|ui| ui.setup = None);
                return Action::Close;
            }
            if with_ui(|ui| ui.checking) == Some(true) {
                return Action::Stay;
            }
            let provider = v.selected(id::PROVIDER).min(PROVIDERS.len() - 1);
            let p = &PROVIDERS[provider];
            let mut keys = Vec::new();
            for (field, env) in [(id::KEY, p.key_env), (id::OPENAI, Some("OPENAI_API_KEY"))] {
                let typed = v.text(field).trim();
                let Some(env) = env else { continue };
                if typed.is_empty() || keys.iter().any(|(e, _)| *e == env) {
                    continue;
                }
                if let Err(e) = crate::secrets::check_value(typed) {
                    ctx.set_status(id::STATUS, &e);
                    return Action::Stay;
                }
                keys.push((env, typed.to_string()));
            }
            if let Some(env) = p.key_env
                && !keys.iter().any(|(e, _)| *e == env)
                && !matches!(credentials::load(env), Ok(Some(_)))
            {
                ctx.set_status(
                    id::STATUS,
                    &format!("Paste your {} key first ({}).", p.name, p.key_hint),
                );
                return Action::Stay;
            }
            let choice = ModelChoice {
                form: ctx.hwnd().0 as isize,
                first_run,
                provider,
                model: v.text(id::MODEL).trim().to_string(),
                keys,
            };
            if button == id::SAVE {
                return finish_model(choice);
            }
            let Some(done_tx) = with_ui(|ui| {
                ui.checking = true;
                (ui.done_tx.clone(), ui.hwnd.0 as isize)
            }) else {
                return Action::Stay;
            };
            ctx.set_status(id::STATUS, "Checking the key\u{2026}");
            let (tx, hwnd) = done_tx;
            std::thread::spawn(move || {
                let verdicts = choice
                    .keys
                    .iter()
                    .map(|(env, key)| {
                        let vendor = crate::secrets::KEY_ENVS
                            .iter()
                            .find(|k| k.env == *env)
                            .map(|k| k.vendor)
                            .unwrap_or("");
                        (*env, keycheck::check(vendor, key))
                    })
                    .collect();
                if tx.send(Done::Checked(choice, verdicts)).is_ok() {
                    // SAFETY: wakes the UI thread.
                    let _ = unsafe { PostMessageW(Some(hwnd_of(hwnd)), WM_DONE, WPARAM(0), LPARAM(0)) };
                }
            });
            Action::Stay
        }),
    );
    match r {
        Ok(h) => {
            with_ui(|ui| ui.setup = Some(h.0 as isize));
        }
        Err(e) => set_status(&e),
    }
}

fn on_done() {
    let done: Vec<Done> = with_ui(|ui| ui.done.try_iter().collect()).unwrap_or_default();
    for d in done {
        match d {
            Done::Checked(choice, verdicts) => {
                with_ui(|ui| ui.checking = false);
                let form = hwnd_of(choice.form);
                if !winforms::is_open(form) {
                    continue; // closed meanwhile: nothing is saved
                }
                let refused = verdicts.iter().find_map(|(env, v)| match v {
                    Some(v) if !key_check::saves(*v) => Some((*env, *v)),
                    _ => None,
                });
                if let Some((env, v)) = refused {
                    let who = crate::secrets::KEY_ENVS
                        .iter()
                        .find(|k| k.env == env)
                        .map(|k| k.label)
                        .unwrap_or(env);
                    winforms::set_text(form, id::STATUS, &key_check::message(v, who));
                    continue;
                }
                if matches!(finish_model(choice), Action::Close) {
                    winforms::dismiss(form);
                }
            }
            Done::UpdateFound(form, python, found) => {
                let form = hwnd_of(form);
                if !winforms::is_open(form) {
                    continue; // cancelled: the answer is dropped
                }
                winforms::dismiss(form);
                with_ui(|ui| ui.updates = None);
                app_log(&match &found {
                    Check::Available { version, .. } => format!("update: {version} available"),
                    Check::UpToDate(_) => "update: up to date".into(),
                    Check::Unavailable { message, .. } => format!("update: none ({message})"),
                });
                update_answer(python, found);
            }
            Done::UpdateProgress(form, p) => {
                let form = hwnd_of(form);
                if winforms::is_open(form) {
                    winforms::set_text(form, id::STATUS, &format!("Downloading\u{2026} {p}%"));
                }
            }
            Done::UpdateReady(form, r) => {
                with_ui(|ui| ui.updating = false);
                let form = hwnd_of(form);
                let open = winforms::is_open(form);
                match r {
                    Err(e) => {
                        app_log(&format!("update: not run: {e}"));
                        if open {
                            winforms::set_text(form, id::STATUS, &e);
                        }
                    }
                    Ok(d) if !open => app_log(&format!("update: {} verified, not run (closed)", d.version)),
                    Ok(d) => {
                        winforms::set_text(form, id::STATUS, "Verified. Starting the installer\u{2026}");
                        match updates::install(&d.path) {
                            Ok(()) => {
                                app_log(&format!("update: installer started for {}", d.version));
                                winforms::dismiss(form);
                                // Freefall closes, and its brain with it, so the
                                // installer can replace their files.
                                if let Some(h) = with_ui(|ui| ui.hwnd) {
                                    // SAFETY: our own window; WM_DESTROY ends the message loop.
                                    let _ = unsafe { DestroyWindow(h) };
                                }
                            }
                            Err(e) => {
                                app_log(&format!("update: {e}"));
                                winforms::set_text(form, id::STATUS, &e);
                            }
                        }
                    }
                }
            }
        }
    }
}

/// Save the model and its keys; then setup's next step, or a new session.
fn finish_model(choice: ModelChoice) -> Action {
    let form = hwnd_of(choice.form);
    for (env, key) in &choice.keys {
        if let Err(e) = credentials::save(env, key) {
            winforms::set_text(form, id::STATUS, &e);
            return Action::Stay;
        }
    }
    let spec = PROVIDERS[choice.provider].spec(Some(&choice.model));
    if let Err(e) = update(|s| s.provider = spec) {
        winforms::set_text(form, id::STATUS, &e);
        return Action::Stay;
    }
    let openai = matches!(credentials::load("OPENAI_API_KEY"), Ok(Some(_)));
    with_ui(|ui| {
        ui.openai_key = openai;
        ui.setup = None;
    });
    let s = settings();
    let recipients = s.recipients(openai);
    if choice.first_run || !s.consent_covers(&recipients) {
        consent_form(recipients, choice.first_run || !s.onboarded);
    } else {
        start_session();
    }
    refresh_tray();
    Action::Close
}

/// Setup step 2: who receives the screen, before anything is sent.
fn consent_form(recipients: Vec<String>, first_run: bool) {
    let title = if first_run {
        "Set up JARVIS (2 of 3): what is shared"
    } else {
        "JARVIS shares with someone new"
    };
    let form = Form::new(title)
        .text(&app_model::first_run(&recipients))
        .text(
            "It sends nothing until you talk to it or ask from the tray icon. Windows draws a yellow \
             border around what is shared. Esc twice stops everything.",
        )
        .button(id::AGREE, "I agree")
        .button(IDCANCEL, "Not now");
    let r = winforms::open(
        form,
        Box::new(move |_, button, _| {
            if button != id::AGREE {
                set_status("Not set up: nothing is shared");
                return Action::Close;
            }
            report(update(|s| s.accept(&recipients)));
            if first_run {
                tips_form();
            } else {
                start_session();
            }
            Action::Close
        }),
    );
    if let Err(e) = r {
        set_status(&e);
    }
}

/// Setup step 3: how to use it.
fn tips_form() {
    let s = settings();
    // Speech to text set (a local one too), or the wake word does the talking.
    let voice = if with_ui(|ui| ui.openai_key) == Some(true) || s.stt.is_some() || !s.push_to_talk {
        ""
    } else {
        " Voice needs an OpenAI key (speech to text): add one under Model and keys."
    };
    let form = Form::new("Set up JARVIS (3 of 3): ready")
        .text(&format!(
            "{}. Or click the tray icon and type it.{voice}",
            if s.push_to_talk {
                "Hold Ctrl+Space and say what to do; let go to send"
            } else {
                "Say \"Jarvis\" and what to do"
            }
        ))
        .text(&format!(
            "JARVIS starts in {} mode. Change it from the tray icon's menu, under Mode.",
            mode_name(s.mode())
        ))
        .check(id::SPEAK, "Speak replies aloud", s.speak_replies)
        .check(id::LOGIN, "Start JARVIS when I sign in", startup::enabled())
        .button(id::OK, "Start");
    let r = winforms::open(
        form,
        Box::new(|_, button, v| {
            let speak = v.checked(id::SPEAK);
            if button == id::OK {
                report(startup::set(v.checked(id::LOGIN)));
            }
            report(update(|s| {
                s.onboarded = true;
                s.speak_replies = speak;
            }));
            send(Request::SpeakReplies(speak));
            start_session();
            refresh_tray();
            Action::Close
        }),
    );
    if let Err(e) = r {
        set_status(&e);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn private_mode_takes_an_apps_file_name() {
        assert_eq!(app_name(" Notepad.exe "), Some("Notepad".into()));
        assert_eq!(app_name("msedge"), Some("msedge".into()));
        assert_eq!(app_name("Code - Insiders"), Some("Code - Insiders".into()));
        assert_eq!(app_name(r"C:\x\notepad.exe"), None);
        assert_eq!(app_name("a\"b"), None);
        assert_eq!(app_name(""), None);
    }

    #[test]
    fn every_mode_has_a_name() {
        for (_, m, _) in app_menu::MODES {
            assert!(!mode_name(m).is_empty());
        }
    }
}
