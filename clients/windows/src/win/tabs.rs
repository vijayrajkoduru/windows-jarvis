//! Show an address in the browser tab that has it already, through UI
//! Automation: read the tab names and the address bar, select the tab, and,
//! when a site's tab is to show another page of the site, put the address in
//! its address bar. No page content is read. The Return for the address bar is
//! posted to that browser window itself, so it can never reach another app.
//! Chromium browsers only (Edge, Chrome, Brave); others open a new tab as
//! before. Which tab is meant is decided in [`crate::browser_tabs`].

use std::time::Duration;

use windows::Win32::Foundation::{LPARAM, WPARAM};
use windows::Win32::System::Com::{CLSCTX_INPROC_SERVER, CoCreateInstance};
use windows::Win32::UI::Accessibility::{
    CUIAutomation, IUIAutomation, IUIAutomationCacheRequest, IUIAutomationCondition, IUIAutomationElement,
    IUIAutomationSelectionItemPattern, IUIAutomationValuePattern, TreeScope_Children, UIA_ClassNamePropertyId,
    UIA_ControlTypePropertyId, UIA_DocumentControlTypeId, UIA_EditControlTypeId, UIA_NamePropertyId,
    UIA_SelectionItemPatternId, UIA_TabItemControlTypeId, UIA_ValuePatternId,
};
use windows::Win32::UI::WindowsAndMessaging::{PostMessageW, WM_KEYDOWN, WM_KEYUP};
use windows::core::{BSTR, Result};

use super::open::{to_front, until};
use super::probe;
use crate::browser_tabs::{self as tabs, Site};

/// The address bar's class in every Chromium browser.
const ADDRESS_BAR: &str = "OmniboxViewViews";
/// A browser's own controls are about 60; a window is never read further.
const MAX_NODES: usize = 500;
const MAX_DEPTH: usize = 20;
/// Tabs to try before a new one is opened.
const MAX_TRIES: usize = 3;
const RETURN: usize = 0x0D;

struct Window {
    hwnd: isize,
    bar: IUIAutomationElement,
    tabs: Vec<(IUIAutomationElement, String)>,
}

struct Reader {
    uia: IUIAutomation,
    cache: IUIAutomationCacheRequest,
    all: IUIAutomationCondition,
}

fn value(e: &IUIAutomationElement) -> Result<IUIAutomationValuePattern> {
    // SAFETY: a pattern query on a live element; a closed one is an error.
    unsafe { e.GetCurrentPatternAs(UIA_ValuePatternId) }
}

fn address(bar: &IUIAutomationElement) -> String {
    // SAFETY: as above.
    value(bar)
        .and_then(|v| unsafe { v.CurrentValue() })
        .map(|s| s.to_string())
        .unwrap_or_default()
}

fn has_keys(e: &IUIAutomationElement) -> bool {
    // SAFETY: as above.
    unsafe { e.CurrentHasKeyboardFocus() }.is_ok_and(|b| b.as_bool())
}

impl Reader {
    fn new() -> Result<Reader> {
        // SAFETY: COM is initialized on this thread by the caller.
        unsafe {
            let uia: IUIAutomation = CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER)?;
            let cache = uia.CreateCacheRequest()?;
            for id in [UIA_ControlTypePropertyId, UIA_ClassNamePropertyId, UIA_NamePropertyId] {
                cache.AddProperty(id)?;
            }
            let all = uia.ControlViewCondition()?;
            Ok(Reader { uia, cache, all })
        }
    }

    /// The window's tabs and address bar; None without one (an app window).
    fn window(&self, hwnd: isize) -> Option<Window> {
        // SAFETY: reads on live elements; a window that closes gives errors.
        unsafe {
            let root = self.uia.ElementFromHandle(probe::hwnd(hwnd)).ok()?;
            let (mut bar, mut found, mut seen) = (None, Vec::new(), 0);
            let mut left = vec![(root, 0)];
            while let Some((e, depth)) = left.pop() {
                let Ok(children) = e.FindAllBuildCache(TreeScope_Children, &self.all, &self.cache) else {
                    continue;
                };
                for i in 0..children.Length().unwrap_or(0) {
                    let Ok(c) = children.GetElement(i) else { continue };
                    seen += 1;
                    if seen > MAX_NODES {
                        return None;
                    }
                    let kind = c.CachedControlType().unwrap_or_default();
                    if kind == UIA_TabItemControlTypeId {
                        let name = c.CachedName().map(|s| s.to_string()).unwrap_or_default();
                        found.push((c, name));
                    } else if kind == UIA_EditControlTypeId {
                        if c.CachedClassName().is_ok_and(|s| s == ADDRESS_BAR) {
                            bar.get_or_insert(c);
                        }
                    } else if kind != UIA_DocumentControlTypeId && depth < MAX_DEPTH {
                        left.push((c, depth + 1)); // never into the page itself
                    }
                }
            }
            Some(Window {
                hwnd,
                bar: bar?,
                tabs: found,
            })
        }
    }
}

/// Is it the tab that shows now?
fn selected(tab: &IUIAutomationElement) -> bool {
    // SAFETY: a pattern query on a live element.
    unsafe {
        tab.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
            .and_then(|p| p.CurrentIsSelected())
    }
    .is_ok_and(|b| b.as_bool())
}

fn select(tab: &IUIAutomationElement) -> bool {
    // SAFETY: as above.
    selected(tab)
        || unsafe {
            tab.GetCurrentPatternAs::<IUIAutomationSelectionItemPattern>(UIA_SelectionItemPatternId)
                .and_then(|p| p.Select())
        }
        .is_ok()
}

/// Load `to` in the tab that `w` shows. False: it did not, and nothing was sent.
fn go(w: &Window, to: &str) -> bool {
    // The Return goes to what has the keys in that window: only ever its address bar.
    // SAFETY: calls on live elements, and two messages to the browser's own window.
    unsafe {
        if w.bar.SetFocus().is_err() || !until(Duration::from_millis(800), || has_keys(&w.bar)) {
            return false;
        }
        if value(&w.bar).and_then(|v| v.SetValue(&BSTR::from(to))).is_err()
            || !until(Duration::from_millis(500), || address(&w.bar) == to)
            || !has_keys(&w.bar)
        {
            return false;
        }
        let window = Some(probe::hwnd(w.hwnd));
        let sent = PostMessageW(window, WM_KEYDOWN, WPARAM(RETURN), LPARAM(0x001C_0001));
        let _ = PostMessageW(window, WM_KEYUP, WPARAM(RETURN), LPARAM(0xC01C_0001));
        // The page takes the keys once it loads.
        sent.is_ok() && until(Duration::from_millis(1500), || !has_keys(&w.bar))
    }
}

/// Bring the tab with `to` to the front, or the tab of its `site` after
/// loading `to` in it. `windows`: the browser's, topmost first. False: there
/// is no such tab, so `to` needs a new one.
pub fn show(to: &str, site: Option<&Site>, windows: &[isize]) -> bool {
    let Ok(reader) = Reader::new() else { return false };
    let windows: Vec<Window> = windows.iter().filter_map(|h| reader.window(*h)).collect();
    if let Some(w) = windows.iter().find(|w| tabs::same_page(to, &address(&w.bar))) {
        return to_front(w.hwnd).is_ok();
    }
    let Some(site) = site else { return false };
    let home = tabs::is_home(to);
    if !home && !site.replace {
        return false;
    }
    let mut mine: Vec<(&Window, &IUIAutomationElement, &str)> = windows
        .iter()
        .flat_map(|w| w.tabs.iter().map(move |(t, name)| (w, t, name.as_str())))
        .filter(|(_, _, name)| site.has_tab(name))
        .collect();
    // The tab about the same thing, then the one that shows now, then the first.
    mine.sort_by_key(|(_, t, name)| (std::cmp::Reverse(tabs::words_shared(to, name)), !selected(t)));
    for (w, tab, _) in mine.into_iter().take(MAX_TRIES) {
        if !select(tab) || !until(Duration::from_millis(1500), || site.has_page(&address(&w.bar))) {
            continue;
        }
        if to_front(w.hwnd).is_err() {
            return false;
        }
        return home || tabs::same_page(to, &address(&w.bar)) || go(w, to);
    }
    false
}

#[cfg(test)]
mod tests {
    use std::io::{Read, Write};
    use std::process::Command;

    use super::*;
    use windows::Win32::UI::WindowsAndMessaging::WM_CLOSE;

    /// A browser of its own (an empty profile in TEMP) with pages from this
    /// test: the page that is open comes back, another page of the site takes
    /// its tab, and a tab behind is found. `cargo test -- --ignored`.
    #[test]
    #[ignore = "opens a browser window on the desktop"]
    fn a_page_comes_back_in_its_own_tab() {
        super::super::init().unwrap();
        let server = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let host = format!("127.0.0.1:{}", server.local_addr().unwrap().port());
        std::thread::spawn(move || {
            for mut c in server.incoming().flatten() {
                let mut buf = [0u8; 2048];
                let n = c.read(&mut buf).unwrap_or(0);
                let asked = String::from_utf8_lossy(&buf[..n]).to_string();
                let page = asked.split(['/', ' ']).nth(2).unwrap_or_default().to_string();
                let body = format!("<title>{page} - YouTube</title><input autofocus>{page}");
                let _ = write!(
                    c,
                    "HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
            }
        });
        let profile = std::env::temp_dir().join(format!("jarvis-tabs-{}", std::process::id()));
        let page = |name: &str| format!("http://{host}/{name}");
        let exe = std::env::var("JARVIS_TEST_BROWSER")
            .unwrap_or(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe".into());
        let mut browser = Command::new(exe)
            .arg(format!("--user-data-dir={}", profile.display()))
            .args(["--no-first-run", "--no-default-browser-check", "--window-size=800,500"])
            // The process started here stays the browser, with nothing of the user's in it.
            .args([
                "--edge-skip-compat-layer-relaunch",
                "--disable-extensions",
                "--disable-sync",
            ])
            .args([page("onions"), page("tomatoes")])
            .spawn()
            .unwrap();
        let pid = browser.id();
        let mine = || -> Vec<isize> {
            probe::raw_windows()
                .iter()
                .filter(|w| w.pid == pid && w.visible && !w.tool)
                .map(|w| w.hwnd)
                .collect()
        };
        let reader = Reader::new().unwrap();
        let state = || {
            let w = mine().first().and_then(|h| reader.window(*h));
            w.map_or((0, String::new()), |w| (w.tabs.len(), address(&w.bar)))
        };
        let ready = until(Duration::from_secs(15), || {
            state().0 == 2 && state().1.contains("onions")
        });
        std::thread::sleep(Duration::from_secs(1));
        let site = Site {
            host: host.clone(),
            title: "YouTube",
            replace: true,
        };
        let mut seen = vec![(ready, state())];
        for name in ["onions", "tomatoes", "curry", "curry", "onions"] {
            let started = std::time::Instant::now();
            let shown = show(&page(name), Some(&site), &mine());
            println!("{name}: {shown} in {:?}", started.elapsed());
            std::thread::sleep(Duration::from_millis(700));
            seen.push((shown, state()));
        }
        let home = show(&format!("http://{host}/"), Some(&site), &mine());
        let other = show("https://example.com/", None, &mine());
        let after = state();
        for h in mine() {
            // SAFETY: closes the window this test opened.
            let _ = unsafe { PostMessageW(Some(probe::hwnd(h)), WM_CLOSE, WPARAM(0), LPARAM(0)) };
        }
        if !until(Duration::from_secs(5), || browser.try_wait().is_ok_and(|s| s.is_some())) {
            let _ = browser.kill();
        }
        std::thread::sleep(Duration::from_millis(500));
        let _ = std::fs::remove_dir_all(profile);
        println!("{seen:?} {after:?}");
        let names = ["onions", "onions", "tomatoes", "curry", "curry", "onions"];
        for ((shown, (count, address)), name) in seen.iter().zip(names) {
            assert!(shown, "{name}");
            assert_eq!(*count, 2, "{name}: no new tab");
            assert!(tabs::same_page(address, &page(name)), "{name}: {address}");
        }
        assert!(home && !other);
        assert_eq!(after.0, 2);
    }
}
