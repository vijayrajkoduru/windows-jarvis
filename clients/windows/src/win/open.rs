//! `open "name"`: the apps of the Start menu's list (shell:AppsFolder), the
//! user's folders and the default browser. An app that is open already comes
//! forward instead of starting again. Which name means what is in
//! [`crate::open_names`]; what an address may be, in the core's `open`.

use std::ffi::c_void;
use std::sync::mpsc;
use std::time::{Duration, Instant};

use freefall_client_core::open::{Found, Kind, NOT_FOUND, Opener};
use freefall_client_core::privacy::TargetBinding;
use windows::Win32::Foundation::{CloseHandle, HWND, PROPERTYKEY};
use windows::Win32::Storage::Packaging::Appx::GetApplicationUserModelId;
use windows::Win32::System::Com::{
    COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoInitializeEx, CoTaskMemFree, CoUninitialize,
};
use windows::Win32::System::Threading::{OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};
use windows::Win32::UI::Input::KeyboardAndMouse::{
    INPUT, INPUT_0, INPUT_MOUSE, MOUSEEVENTF_MOVE, MOUSEINPUT, SendInput,
};
use windows::Win32::UI::Shell::{
    ASSOCF_NONE, ASSOCSTR_EXECUTABLE, AssocQueryStringW, BHID_EnumItems, FOLDERID_AppsFolder, FOLDERID_Desktop,
    FOLDERID_Documents, FOLDERID_Downloads, FOLDERID_Music, FOLDERID_Pictures, FOLDERID_Profile, FOLDERID_Videos,
    IEnumShellItems, IShellItem, IShellItem2, KF_FLAG_DEFAULT, SHGetKnownFolderItem, SHGetKnownFolderPath,
    SIGDN_NORMALDISPLAY, SIGDN_PARENTRELATIVEPARSING, ShellExecuteW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AllowSetForegroundWindow, GetForegroundWindow, GetWindowTextW, GetWindowThreadProcessId, IsIconic, SW_MINIMIZE,
    SW_RESTORE, SW_SHOWNOACTIVATE, SW_SHOWNORMAL, SetForegroundWindow, ShowWindowAsync,
};
use windows::core::{GUID, HSTRING, Interface, PCWSTR, PWSTR, w};

use super::{probe, tabs};
use crate::browser_tabs;
use crate::keys::EXTRA_INFO;
use crate::open_names::{self as names, Folder};
use crate::winlist::{self, RawWindow};

/// How long a starting app may take to show its window. Not an error after
/// that: big apps are slower, and the next screenshot shows what is there.
const START_WAIT: Duration = Duration::from_secs(8);
/// How long the launch itself may take (a UAC question holds it).
const LAUNCH_WAIT: Duration = Duration::from_secs(5);
/// How long finding a page among the open tabs may take (a browser that hangs).
const TABS_WAIT: Duration = Duration::from_secs(8);
const APPS: &str = "shell:AppsFolder\\";
const WINDOW: &str = "window:";
const EXPLORER_ID: &str = "Microsoft.Windows.Explorer";
const EXPLORER_CLASS: &str = "CabinetWClass";
/// System.Link.TargetParsingPath: the program behind a Start menu shortcut.
const LINK_TARGET: PROPERTYKEY = PROPERTYKEY {
    fmtid: GUID::from_u128(0xb9b4b3fc_2b51_4a42_b5d8_324146afcf25),
    pid: 2,
};

#[derive(Debug, Clone, Default)]
struct App {
    name: String,
    /// What ShellExecute opens: the AppsFolder item, or the browser's path.
    launch: String,
    /// The program's path, when the list knows it.
    exe: Option<String>,
}

#[derive(Default)]
pub struct WinOpener {
    /// The list as of the last `find` (apps come and go: read every time).
    apps: Vec<App>,
}

/// `f` on a thread of its own with the apartment the shell wants, for at most
/// `wait`. None: it has not answered; it goes on by itself.
fn on_shell_thread<R: Send + 'static>(wait: Duration, f: impl FnOnce() -> R + Send + 'static) -> Option<R> {
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        // SAFETY: balanced by CoUninitialize below when it succeeded.
        let com = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) };
        let _ = tx.send(f());
        if com.is_ok() {
            // SAFETY: this thread's own successful CoInitializeEx; `f`'s COM objects are gone.
            unsafe { CoUninitialize() };
        }
    });
    rx.recv_timeout(wait).ok()
}

/// A string the shell allocated, freed here.
fn take(s: windows::core::Result<PWSTR>) -> Option<String> {
    let p = s.ok().filter(|p| !p.is_null())?;
    // SAFETY: a NUL-terminated string from the shell, freed once after the copy.
    unsafe {
        let text = p.to_string().ok();
        CoTaskMemFree(Some(p.0 as *const c_void));
        text.filter(|t| !t.is_empty())
    }
}

/// Every app in the Start menu's list.
fn installed() -> Vec<App> {
    let mut apps = Vec::new();
    // SAFETY: plain shell calls on objects owned here; strings are freed by `take`.
    unsafe {
        let Ok(folder) = SHGetKnownFolderItem::<IShellItem>(&FOLDERID_AppsFolder, KF_FLAG_DEFAULT, None) else {
            return apps;
        };
        let Ok(items) = folder.BindToHandler::<_, IEnumShellItems>(None, &BHID_EnumItems) else {
            return apps;
        };
        loop {
            let mut next = [None];
            let mut got = 0u32;
            if items.Next(&mut next, Some(&mut got)).is_err() || got == 0 {
                return apps;
            }
            let [Some(item)] = next else { return apps };
            let (Some(name), Some(id)) = (
                take(item.GetDisplayName(SIGDN_NORMALDISPLAY)),
                take(item.GetDisplayName(SIGDN_PARENTRELATIVEPARSING)),
            ) else {
                continue;
            };
            let exe = item
                .cast::<IShellItem2>()
                .ok()
                .and_then(|i| take(i.GetString(&LINK_TARGET)))
                .filter(|p| p.to_lowercase().ends_with(".exe"));
            apps.push(App {
                name,
                launch: format!("{APPS}{id}"),
                exe,
            });
        }
    }
}

/// The program that opens https addresses.
fn browser() -> Option<App> {
    let mut buf = [0u16; 1024];
    let mut len = buf.len() as u32;
    // SAFETY: buf holds len u16s.
    unsafe {
        AssocQueryStringW(
            ASSOCF_NONE,
            ASSOCSTR_EXECUTABLE,
            w!("https"),
            w!("open"),
            Some(PWSTR(buf.as_mut_ptr())),
            &mut len,
        )
    }
    .ok()
    .ok()?;
    let exe = String::from_utf16_lossy(&buf[..(len as usize).saturating_sub(1)]);
    (exe.to_lowercase().ends_with(".exe")).then(|| App {
        name: "browser".into(),
        launch: exe.clone(),
        exe: Some(exe),
    })
}

fn folder_path(f: Folder) -> Option<String> {
    let id = match f {
        Folder::Home => &FOLDERID_Profile,
        Folder::Desktop => &FOLDERID_Desktop,
        Folder::Documents => &FOLDERID_Documents,
        Folder::Downloads => &FOLDERID_Downloads,
        Folder::Pictures => &FOLDERID_Pictures,
        Folder::Music => &FOLDERID_Music,
        Folder::Videos => &FOLDERID_Videos,
    };
    // SAFETY: a known folder id; `take` frees the path.
    take(unsafe { SHGetKnownFolderPath(id, KF_FLAG_DEFAULT, None) })
}

fn title(h: HWND) -> String {
    let mut buf = [0u16; 512];
    // SAFETY: a valid out buffer; a stale handle yields 0 characters.
    let n = unsafe { GetWindowTextW(h, &mut buf) };
    String::from_utf16_lossy(&buf[..n.max(0) as usize])
}

/// Windows a person would call open, topmost first (minimized ones too).
fn shown() -> Vec<(RawWindow, String)> {
    probe::raw_windows()
        .into_iter()
        .filter(|w| w.visible && !w.cloaked && !w.tool)
        .map(|w| (title(probe::hwnd(w.hwnd)), w))
        .filter(|(t, _)| !t.is_empty())
        .map(|(t, w)| (w, t))
        .collect()
}

/// The Store app id of a process; None for an ordinary program.
fn store_id(pid: u32) -> Option<String> {
    // SAFETY: query access only; the handle is closed below; buf holds len u16s.
    unsafe {
        let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid).ok()?;
        let mut buf = [0u16; 512];
        let mut len = buf.len() as u32;
        let got = GetApplicationUserModelId(process, &mut len, Some(PWSTR(buf.as_mut_ptr())));
        let _ = CloseHandle(process);
        got.is_ok()
            .then(|| String::from_utf16_lossy(&buf[..(len as usize).saturating_sub(1)]))
    }
}

fn is_of(w: &RawWindow, title: &str, app: &App) -> bool {
    let id = app.launch.strip_prefix(APPS).unwrap_or_default();
    if id == EXPLORER_ID {
        return w.class == EXPLORER_CLASS;
    }
    let (pid, _) = winlist::owner(w);
    match &app.exe {
        Some(exe) if names::is_host(exe) => names::in_title(&app.name, title),
        Some(exe) => probe::image_path(pid).is_some_and(|p| p.eq_ignore_ascii_case(exe)),
        None => store_id(pid).is_some_and(|s| s.eq_ignore_ascii_case(id)),
    }
}

fn window_of(app: &App) -> Option<isize> {
    shown()
        .into_iter()
        .find(|(w, title)| is_of(w, title, app))
        .map(|(w, _)| w.hwnd)
}

/// Show an address in the tab that has it, or that is its site's. False: no such tab.
fn in_open_tab(address: &str, browser: &App) -> bool {
    let windows: Vec<isize> = shown()
        .iter()
        .filter(|(w, title)| is_of(w, title, browser))
        .map(|(w, _)| w.hwnd)
        .collect();
    if windows.is_empty() {
        return false;
    }
    let address = address.to_string();
    on_shell_thread(TABS_WAIT, move || {
        tabs::show(&address, browser_tabs::site(&address).as_ref(), &windows)
    })
    .unwrap_or(false)
}

fn in_front(h: isize) -> bool {
    // SAFETY: a plain query.
    unsafe { GetForegroundWindow() }.0 as isize == h
}

pub(super) fn until(wait: Duration, mut done: impl FnMut() -> bool) -> bool {
    let end = Instant::now() + wait;
    loop {
        if done() {
            return true;
        }
        if Instant::now() > end {
            return false;
        }
        std::thread::sleep(Duration::from_millis(40));
    }
}

/// Windows lets only the program that had the last input put a window in
/// front. A mouse move by nothing, tagged as the agent's own, counts.
fn may_set_front() {
    let nothing = INPUT {
        r#type: INPUT_MOUSE,
        Anonymous: INPUT_0 {
            mi: MOUSEINPUT {
                dwFlags: MOUSEEVENTF_MOVE,
                dwExtraInfo: EXTRA_INFO,
                ..Default::default()
            },
        },
    };
    // SAFETY: one initialized record; any process may then take the front (the app being opened).
    unsafe {
        SendInput(&[nothing], size_of::<INPUT>() as i32);
        let _ = AllowSetForegroundWindow(u32::MAX);
    }
}

pub(super) fn to_front(h: isize) -> Result<(), String> {
    let hwnd = probe::hwnd(h);
    // SAFETY: show and activate calls on a window handle; a stale one fails harmlessly.
    unsafe {
        if IsIconic(hwnd).as_bool() {
            let _ = ShowWindowAsync(hwnd, SW_RESTORE);
            until(Duration::from_secs(1), || !IsIconic(hwnd).as_bool());
        }
        for again in [false, true] {
            if again {
                // Restoring a window activates it where asking did not.
                let _ = ShowWindowAsync(hwnd, SW_MINIMIZE);
                let _ = ShowWindowAsync(hwnd, SW_RESTORE);
            }
            may_set_front();
            let _ = SetForegroundWindow(hwnd);
            if until(Duration::from_millis(700), || in_front(h)) {
                return Ok(());
            }
        }
    }
    Err("open_not_in_front: Windows kept another window in front".into())
}

/// ShellExecute's "open"; what it opens was found or checked before.
fn launch(what: &str, front: bool) -> Result<(), String> {
    if front {
        may_set_front();
    }
    let what = HSTRING::from(what);
    let show = if front { SW_SHOWNORMAL } else { SW_SHOWNOACTIVATE };
    let code = on_shell_thread(LAUNCH_WAIT, move || {
        // SAFETY: the "open" verb on one item, without parameters.
        unsafe { ShellExecuteW(None, w!("open"), &what, PCWSTR::null(), PCWSTR::null(), show) }.0 as isize
    });
    match code {
        Some(code) if code <= 32 => Err("open_failed".into()),
        _ => Ok(()), // None: still opening, or Windows asks the user
    }
}

/// Start `what` and bring forward the window that `is_it` finds, when a new
/// one comes. An app that shows its window itself is left alone.
fn launch_and_show(what: &str, front: bool, is_it: impl Fn(&RawWindow, &str) -> bool) -> Result<(), String> {
    let before: Vec<isize> = shown().iter().map(|(w, _)| w.hwnd).collect();
    launch(what, front)?;
    if !front {
        return Ok(());
    }
    let mut new = None;
    until(START_WAIT, || {
        // SAFETY: a plain query.
        let now = unsafe { GetForegroundWindow() }.0 as isize;
        new = shown()
            .into_iter()
            .find(|(w, title)| !before.contains(&w.hwnd) && (w.hwnd == now || is_it(w, title)))
            .map(|(w, _)| w.hwnd);
        new.is_some()
    });
    match new {
        Some(h) if !in_front(h) => to_front(h),
        _ => Ok(()),
    }
}

impl WinOpener {
    fn app(&self, i: usize) -> Found {
        Found {
            kind: Kind::App,
            name: self.apps[i].name.clone(),
            id: self.apps[i].launch.clone(),
        }
    }
}

impl Opener for WinOpener {
    fn front_has_address_bar(&mut self) -> bool {
        // SAFETY: plain queries; a null or stale window gives process 0.
        let mut pid = 0u32;
        unsafe { GetWindowThreadProcessId(GetForegroundWindow(), Some(&mut pid)) };
        probe::image_path(pid).is_none_or(|exe| names::has_address_bar(&exe))
    }

    fn find(&mut self, name: &str) -> Option<Found> {
        self.apps = on_shell_thread(LAUNCH_WAIT, installed).unwrap_or_default();
        let list: Vec<String> = self.apps.iter().map(|a| a.name.clone()).collect();
        let browser = |apps: &mut Vec<App>| {
            let b = browser()?;
            // By its own name when the list has it ("Microsoft Edge").
            let same = |a: &App| {
                a.exe
                    .as_ref()
                    .zip(b.exe.as_ref())
                    .is_some_and(|(x, y)| x.eq_ignore_ascii_case(y))
            };
            Some(apps.iter().position(same).unwrap_or_else(|| {
                apps.push(b);
                apps.len() - 1
            }))
        };
        let clauses = names::clauses(name);
        for said in &clauses {
            if let Some(path) = names::folder(said).and_then(folder_path) {
                return Some(Found {
                    kind: Kind::Folder,
                    name: said.clone(),
                    id: path,
                });
            }
            let app = if names::is_browser(said) {
                browser(&mut self.apps)
            } else {
                names::pick(said, &list)
            };
            if let Some(i) = app {
                return Some(self.app(i));
            }
            if let Some((w, _)) = shown().into_iter().find(|(_, title)| names::in_title(said, title)) {
                return Some(Found {
                    kind: Kind::App,
                    name: said.clone(),
                    id: format!("{WINDOW}{}", w.hwnd),
                });
            }
            if let Some(address) = names::site(said) {
                return Some(Found {
                    kind: Kind::Url,
                    name: said.clone(),
                    id: address.into(),
                });
            }
        }
        if let Some(i) = clauses.iter().find_map(|said| names::pick_close(said, &list)) {
            return Some(self.app(i));
        }
        if names::says_browser(name) {
            return browser(&mut self.apps).map(|i| self.app(i));
        }
        None
    }

    fn open(&mut self, found: &Found, front: bool) -> Result<(), String> {
        if found.kind == Kind::Folder {
            return launch_and_show(&found.id, front, |w, _| w.class == EXPLORER_CLASS);
        }
        if found.kind != Kind::App {
            let app = browser().filter(|_| front && found.kind == Kind::Url);
            if app.as_ref().is_some_and(|app| in_open_tab(&found.id, app)) {
                return Ok(());
            }
            // The browser shows the page itself; it may be behind, though.
            launch(&found.id, front)?;
            let Some(app) = app else { return Ok(()) };
            let shows = || {
                shown()
                    .iter()
                    .any(|(w, title)| in_front(w.hwnd) && is_of(w, title, &app))
            };
            if until(Duration::from_secs(2), shows) {
                return Ok(());
            }
            let mut window = None;
            until(START_WAIT, || {
                window = window_of(&app);
                window.is_some()
            });
            return window.map_or(Ok(()), to_front);
        }
        if let Some(h) = found.id.strip_prefix(WINDOW) {
            let h = h.parse::<isize>().map_err(|_| NOT_FOUND)?;
            return if front { to_front(h) } else { Ok(()) };
        }
        let app = self.apps.iter().find(|a| a.launch == found.id).ok_or(NOT_FOUND)?;
        match window_of(app) {
            Some(h) if front => to_front(h),
            Some(_) => Ok(()),
            None => launch_and_show(&app.launch, front, |w, title| is_of(w, title, app)),
        }
    }

    fn bring_forward(&mut self, target: TargetBinding) -> Result<(), String> {
        let (h, _) = shown()
            .into_iter()
            .map(|(w, _)| (w.hwnd, winlist::owner(&w).0))
            .find(|(_, pid)| *pid == target.pid && probe::start_time(*pid) == Some(target.start_time))
            .ok_or("off_target_window")?;
        to_front(h)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Looks up only; nothing is opened. Every Windows has these.
    #[test]
    fn this_pcs_apps_and_folders_are_found() {
        let mut o = WinOpener::default();
        let explorer = o.find("File Explorer").expect("File Explorer is in every Start menu");
        assert_eq!((explorer.kind, explorer.name.as_str()), (Kind::App, "File Explorer"));
        assert_eq!(explorer.id, format!("{APPS}{EXPLORER_ID}"));
        let downloads = o.find("the downloads folder").unwrap();
        assert_eq!(downloads.kind, Kind::Folder);
        assert!(std::path::Path::new(&downloads.id).is_dir(), "{}", downloads.id);
        assert_eq!(o.find("zqx no such thing zqx"), None);
    }

    /// Opens Calculator on the real desktop, minimizes it and opens it again:
    /// the same window comes back in front. `cargo test -- --ignored`.
    #[test]
    #[ignore = "opens a window on the desktop"]
    fn an_app_opens_and_an_open_one_comes_forward() {
        use windows::Win32::Foundation::{LPARAM, WPARAM};
        use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_CLOSE};

        super::super::init().unwrap();
        let mut o = WinOpener::default();
        let started = Instant::now();
        let found = o.find("Calculater").expect("Calculator");
        println!("found {found:?} in {:?}", started.elapsed());
        let app = o.apps.iter().find(|a| a.launch == found.id).unwrap().clone();
        assert_eq!(window_of(&app), None, "close Calculator first");
        let started = Instant::now();
        o.open(&found, true).unwrap();
        println!("opened in {:?}", started.elapsed());
        let h = window_of(&app).expect("its window");
        assert!(in_front(h));
        // SAFETY: show and close calls on the window this test opened.
        unsafe {
            let _ = ShowWindowAsync(probe::hwnd(h), SW_MINIMIZE);
            assert!(until(Duration::from_secs(2), || !in_front(h)));
            let started = Instant::now();
            let found = o.find("calculator").unwrap();
            o.open(&found, true).unwrap();
            println!("forward again in {:?}", started.elapsed());
            assert_eq!(window_of(&app), Some(h), "the same window");
            assert!(in_front(h) && !IsIconic(probe::hwnd(h)).as_bool());
            let _ = PostMessageW(Some(probe::hwnd(h)), WM_CLOSE, WPARAM(0), LPARAM(0));
        }
    }

    /// What this PC would open for what people say; nothing is opened.
    #[test]
    #[ignore = "prints this computer's own apps"]
    fn say_what_would_open() {
        let mut o = WinOpener::default();
        for said in std::env::var("SAID").unwrap_or_default().split('|') {
            println!("{said:?} -> {:?}", o.find(said).map(|f| (f.kind, f.name, f.id)));
        }
    }
}
