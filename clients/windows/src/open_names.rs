//! Which app, folder or website a spoken or typed name means, pure. Speech
//! recognition writes "Flame Explorer" for File Explorer, "Edge. Frozen" for
//! Edge, so a name that nothing has is also tried without its tail and
//! against names that are nearly the same.

/// The folders people name. `win/open.rs` maps them to their known folders.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Folder {
    Home,
    Desktop,
    Documents,
    Downloads,
    Pictures,
    Music,
    Videos,
}

/// Lower case words without punctuation.
fn words(s: &str) -> Vec<String> {
    s.split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .map(str::to_lowercase)
        .collect()
}

/// The name without "the", "my" before it and "app", "window" after it.
fn core_words(s: &str) -> Vec<String> {
    let mut w = words(s);
    while w.len() > 1 && ["the", "my", "a", "an", "please"].contains(&w[0].as_str()) {
        w.remove(0);
    }
    while w.len() > 1 && ["app", "application", "program", "window", "please"].contains(&w[w.len() - 1].as_str()) {
        w.pop();
    }
    w
}

/// What was said, then only its first clause ("Edge. Frozen" is "Edge").
pub fn clauses(spoken: &str) -> Vec<String> {
    let mut out = vec![spoken.trim().to_string()];
    if let Some((first, _)) = spoken.split_once(['.', ',', ';', '!', '?'])
        && words(first).concat().len() > 1
    {
        out.push(first.trim().to_string());
    }
    out
}

pub fn folder(spoken: &str) -> Option<Folder> {
    let mut w = core_words(spoken);
    if w.len() > 1 && w[w.len() - 1] == "folder" {
        w.pop();
    }
    Some(match w.join(" ").as_str() {
        "home" => Folder::Home,
        "desktop" => Folder::Desktop,
        "documents" | "document" => Folder::Documents,
        "downloads" | "download" => Folder::Downloads,
        "pictures" | "picture" => Folder::Pictures,
        "music" => Folder::Music,
        "videos" | "movies" => Folder::Videos,
        _ => return None,
    })
}

/// The browser, whichever it is.
/// Does this program (its file name) have an address bar: a browser, or File Explorer.
pub fn has_address_bar(exe: &str) -> bool {
    let file = exe.rsplit(['\\', '/']).next().unwrap_or_default().to_lowercase();
    matches!(
        file.trim_end_matches(".exe"),
        "msedge"
            | "chrome"
            | "firefox"
            | "brave"
            | "opera"
            | "vivaldi"
            | "arc"
            | "chromium"
            | "librewolf"
            | "waterfox"
            | "zen"
            | "duckduckgo"
            | "thorium"
            | "iexplore"
            | "explorer"
    )
}

pub fn is_browser(spoken: &str) -> bool {
    matches!(
        core_words(spoken).join(" ").as_str(),
        "browser" | "web browser" | "internet" | "internet browser" | "default browser" | "web"
    )
}

/// "edit browser" names no app, but it does ask for a browser.
pub fn says_browser(spoken: &str) -> bool {
    words(spoken).iter().any(|w| w == "browser")
}

/// Sites people call by name as if they were apps. Used when no app and no
/// open window has the name.
pub fn site(spoken: &str) -> Option<&'static str> {
    Some(match core_words(spoken).concat().as_str() {
        "whatsapp" | "whatsappweb" => "https://web.whatsapp.com/",
        "youtube" => "https://www.youtube.com/",
        "youtubestudio" => "https://studio.youtube.com/",
        "gmail" => "https://mail.google.com/",
        "google" => "https://www.google.com/",
        "googlemaps" | "maps" => "https://www.google.com/maps",
        "googledrive" => "https://drive.google.com/",
        "facebook" => "https://www.facebook.com/",
        "instagram" => "https://www.instagram.com/",
        "linkedin" => "https://www.linkedin.com/",
        "netflix" => "https://www.netflix.com/",
        "chatgpt" => "https://chatgpt.com/",
        _ => return None,
    })
}

/// Other names for apps, joined without spaces.
const ALIASES: &[(&str, &str)] = &[
    ("explorer", "file explorer"),
    ("fileexplorer", "file explorer"),
    ("files", "file explorer"),
    ("filemanager", "file explorer"),
    ("windowsexplorer", "file explorer"),
    ("mycomputer", "file explorer"),
    ("thispc", "file explorer"),
    ("vscode", "visual studio code"),
    ("cmd", "command prompt"),
    ("powershell", "windows powershell"),
    ("calc", "calculator"),
    ("store", "microsoft store"),
];

/// Start menu entries that are not the app: opened only by their full name.
const NOT_THE_APP: &[&str] = &[
    "uninstall",
    "documentation",
    "docs",
    "manual",
    "manuals",
    "website",
    "license",
    "faqs",
    "samples",
    "notes",
    "readme",
    "reset",
];
const MAKERS: &[&str] = &["microsoft", "google", "windows", "adobe", "mozilla"];

/// The app `spoken` names among `apps` (display names): its full name, then
/// its name without the maker ("chrome"), then all the words ("vlc").
pub fn pick(spoken: &str, apps: &[String]) -> Option<usize> {
    let mut asked = core_words(spoken);
    if asked.is_empty() {
        return None;
    }
    let exact = |asked: &str| apps.iter().position(|a| words(a).concat() == asked);
    let joined = asked.concat();
    if let Some(i) = exact(&joined) {
        return Some(i);
    }
    if let Some((_, name)) = ALIASES.iter().find(|(alias, _)| *alias == joined)
        && let Some(i) = exact(&words(name).concat())
    {
        return Some(i);
    }
    if asked.len() > 1 && asked[asked.len() - 1] == "browser" {
        asked.pop(); // "Edge browser"
    }
    let joined = asked.concat();
    let without_maker = |a: &String| {
        let w = words(a);
        match w.split_first() {
            Some((first, rest)) if !rest.is_empty() && MAKERS.contains(&first.as_str()) => rest.concat(),
            _ => w.concat(),
        }
    };
    if let Some(i) = apps.iter().position(|a| without_maker(a) == joined) {
        return Some(i);
    }
    apps.iter()
        .enumerate()
        .map(|(i, a)| (i, words(a)))
        .filter(|(_, name)| !name.iter().any(|w| NOT_THE_APP.contains(&w.as_str())))
        .filter(|(_, name)| asked.iter().all(|w| name.contains(w)))
        .min_by_key(|(_, name)| (name.len(), name.concat().len()))
        .map(|(i, _)| i)
}

/// The one app whose name is nearly `spoken` (a misheard name). None when
/// two are equally near.
pub fn pick_close(spoken: &str, apps: &[String]) -> Option<usize> {
    let asked = core_words(spoken).concat();
    if asked.chars().count() < 5 {
        return None;
    }
    let mut scores: Vec<(f64, usize)> = apps
        .iter()
        .enumerate()
        .filter(|(_, a)| !words(a).iter().any(|w| NOT_THE_APP.contains(&w.as_str())))
        .map(|(i, a)| (likeness(&asked, &words(a).concat()), i))
        .filter(|(score, _)| *score >= 0.75)
        .collect();
    scores.sort_by(|a, b| b.0.total_cmp(&a.0));
    match scores.as_slice() {
        [(first, _), (second, _), ..] if first - second < 0.01 => None,
        [(_, i), ..] => Some(*i),
        [] => None,
    }
}

/// 1 for the same text, 0 for nothing alike: edits against the longer one.
fn likeness(a: &str, b: &str) -> f64 {
    let (a, b): (Vec<char>, Vec<char>) = (a.chars().collect(), b.chars().collect());
    let longest = a.len().max(b.len());
    if longest == 0 {
        return 0.0;
    }
    let mut row: Vec<usize> = (0..=b.len()).collect();
    for (i, x) in a.iter().enumerate() {
        let mut before = row[0];
        row[0] = i + 1;
        for (j, y) in b.iter().enumerate() {
            let edit = before + usize::from(x != y);
            before = row[j + 1];
            row[j + 1] = edit.min(row[j] + 1).min(before + 1);
        }
    }
    1.0 - row[b.len()] as f64 / longest as f64
}

/// The window title has the whole name in it ("(3) WhatsApp - Edge").
pub fn in_title(spoken: &str, title: &str) -> bool {
    let (asked, title) = (core_words(spoken), words(title));
    asked.concat().chars().count() >= 3 && title.windows(asked.len()).any(|w| w == asked.as_slice())
}

/// Programs that run other programs: their path does not tell which app a
/// window is, its title does.
pub fn is_host(exe_path: &str) -> bool {
    let file = exe_path.rsplit(['\\', '/']).next().unwrap_or_default().to_lowercase();
    let stem = file.strip_suffix(".exe").unwrap_or(&file);
    [
        "python",
        "pythonw",
        "py",
        "pyw",
        "cmd",
        "powershell",
        "pwsh",
        "wscript",
        "cscript",
        "mmc",
        "java",
        "javaw",
        "node",
        "explorer",
        "rundll32",
        "control",
        "wsl",
        "bash",
        "git-bash",
        "mintty",
    ]
    .contains(&stem)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn apps() -> Vec<String> {
        [
            "Access",
            "AgentEditor",
            "Calculator",
            "Command Prompt",
            "DaVinci Control Panels",
            "DaVinci Resolve",
            "Documentation for UWP Apps",
            "EditAI",
            "Excel",
            "File Explorer",
            "Google Chrome",
            "Microsoft Edge",
            "Microsoft Store",
            "Node.js website",
            "Notepad",
            "Outlook",
            "Outlook (classic)",
            "Python 3.13",
            "Python 3.13 Manuals",
            "Settings",
            "Sticky Notes",
            "Tor Browser",
            "Uninstall Node.js",
            "Visual Studio Code",
            "Visual Studio Installer",
            "VLC media player",
            "VLC media player skinned",
            "Windows PowerShell",
            "Word",
        ]
        .map(String::from)
        .to_vec()
    }

    fn picked(spoken: &str) -> Option<String> {
        pick(spoken, &apps()).map(|i| apps()[i].clone())
    }

    #[test]
    fn the_names_people_use_find_the_app() {
        for (spoken, app) in [
            ("Notepad", "Notepad"),
            ("the note pad app", "Notepad"),
            ("file explorer", "File Explorer"),
            ("explorer", "File Explorer"),
            ("chrome", "Google Chrome"),
            ("Edge", "Microsoft Edge"),
            ("edge browser", "Microsoft Edge"),
            ("tor browser", "Tor Browser"),
            ("VS Code", "Visual Studio Code"),
            ("VLC", "VLC media player"),
            ("resolve", "DaVinci Resolve"),
            ("edit ai", "EditAI"),
            ("outlook", "Outlook"),
            ("sticky notes", "Sticky Notes"),
            ("python", "Python 3.13"),
        ] {
            assert_eq!(picked(spoken).as_deref(), Some(app), "{spoken}");
        }
        for spoken in ["YouTube", "node", "the", "", "wordpad", "a file about word counts"] {
            assert_eq!(picked(spoken), None, "{spoken}");
        }
    }

    #[test]
    fn a_misheard_name_finds_the_one_app_that_is_near() {
        let close = |s: &str| pick_close(s, &apps()).map(|i| apps()[i].clone());
        for spoken in ["Flame Explorer", "final explorer", "find explorer", "file explore"] {
            assert_eq!(close(spoken).as_deref(), Some("File Explorer"), "{spoken}");
        }
        assert_eq!(close("notebad").as_deref(), Some("Notepad"));
        for spoken in [
            "edit", "YouTube", "WhatsApp", "notebook", "telegram", "internet", "word",
        ] {
            assert_eq!(close(spoken), None, "{spoken}");
        }
    }

    #[test]
    fn the_first_clause_is_tried_too() {
        assert_eq!(clauses("Edge. Frozen"), ["Edge. Frozen", "Edge"]);
        assert_eq!(clauses(" Notepad "), ["Notepad"]);
        assert_eq!(clauses("Node.js"), ["Node.js", "Node"]);
    }

    #[test]
    fn browsers_folders_and_sites() {
        assert!(is_browser("the browser") && is_browser("internet") && !is_browser("tor browser"));
        assert!(says_browser("Edit browser") && !says_browser("Edge"));
        assert_eq!(folder("my downloads folder"), Some(Folder::Downloads));
        assert_eq!(folder("Desktop"), Some(Folder::Desktop));
        assert_eq!(folder("folder"), None);
        assert_eq!(site("WhatsApp"), Some("https://web.whatsapp.com/"));
        assert_eq!(site("You Tube"), Some("https://www.youtube.com/"));
        assert_eq!(site("my bank"), None);
        assert!(has_address_bar(r"C:\Program Files\Edge\msedge.exe") && has_address_bar(r"C:\Windows\explorer.exe"));
        assert!(!has_address_bar(r"C:\Users\me\Code.exe") && !has_address_bar(""));
    }

    #[test]
    fn a_window_is_known_by_its_title() {
        assert!(in_title("WhatsApp", "(3) WhatsApp - Personal - Microsoft\u{200b} Edge"));
        assert!(in_title("the resume", "resume.docx - Word"));
        assert!(!in_title("app", "WhatsApp"));
        assert!(!in_title("it", "it - Notepad"));
        assert!(is_host(r"C:\Python313\pythonw.exe") && !is_host(r"C:\Windows\notepad.exe"));
    }
}
