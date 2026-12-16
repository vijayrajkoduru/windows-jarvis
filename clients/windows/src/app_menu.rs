//! The tray menu's contents and the status line, on any OS. `win::tray`
//! shows them. Left click opens the ask box; right click this menu.

use freefall_client_core::app::Note;
use freefall_client_core::protocol::Mode;

pub mod cmd {
    pub const ASK: u32 = 1;
    pub const STOP: u32 = 2;
    pub const RECONNECT: u32 = 3;
    pub const MODE_DRY_RUN: u32 = 10;
    pub const MODE_BACKGROUND: u32 = 11;
    pub const MODE_GUIDE: u32 = 12;
    pub const MODE_DRIVE: u32 = 13;
    pub const SPEAK: u32 = 20;
    pub const PRIVATE: u32 = 21;
    pub const KEYS: u32 = 30;
    pub const SETTINGS: u32 = 31;
    pub const LOG: u32 = 32;
    pub const LOGIN: u32 = 33;
    pub const SETUP: u32 = 34;
    pub const UPDATES: u32 = 35;
    pub const QUIT: u32 = 99;
}

#[derive(Clone, Debug, PartialEq)]
pub enum MenuItem {
    Action {
        id: u32,
        label: String,
        enabled: bool,
        checked: bool,
        radio: bool,
    },
    Separator,
    Sub {
        label: String,
        items: Vec<MenuItem>,
    },
}

fn item(id: u32, label: &str) -> MenuItem {
    MenuItem::Action {
        id,
        label: label.into(),
        enabled: true,
        checked: false,
        radio: false,
    }
}

fn with(mut m: MenuItem, enabled: bool, checked: bool, radio: bool) -> MenuItem {
    if let MenuItem::Action {
        enabled: e,
        checked: c,
        radio: r,
        ..
    } = &mut m
    {
        *e = enabled;
        *c = checked;
        *r = radio;
    }
    m
}

/// What the menu shows.
#[derive(Clone, Debug, PartialEq)]
pub struct MenuState {
    pub status: String,
    pub connected: bool,
    pub offline: bool,
    pub busy: bool,
    pub mode: Mode,
    /// The Demo model: it never acts, so only Dry run and Guide.
    pub scripted: bool,
    pub speak: bool,
    pub private_app: Option<String>,
    pub start_at_login: bool,
    pub onboarded: bool,
    /// Ctrl+Space talks; off, the wake word does.
    pub push_to_talk: bool,
}

pub const MODES: [(u32, Mode, &str); 4] = [
    (cmd::MODE_DRY_RUN, Mode::DryRun, "Dry run: show what it would do"),
    (
        cmd::MODE_BACKGROUND,
        Mode::Background,
        "Background: work in one app, your mouse stays yours",
    ),
    (cmd::MODE_GUIDE, Mode::Guide, "Guide: point, never act"),
    (
        cmd::MODE_DRIVE,
        Mode::Drive,
        "Drive: use your mouse and keyboard\u{2026}",
    ),
];

pub fn mode_of(id: u32) -> Option<Mode> {
    MODES.iter().find(|(c, _, _)| *c == id).map(|(_, m, _)| *m)
}

pub fn menu(s: &MenuState) -> Vec<MenuItem> {
    if !s.onboarded {
        return vec![
            with(item(0, &s.status), false, false, false),
            item(cmd::SETUP, "Set up JARVIS\u{2026}"),
            MenuItem::Separator,
            item(cmd::QUIT, "Quit JARVIS"),
        ];
    }
    let modes = MODES
        .iter()
        .map(|(id, m, label)| {
            let allowed = !s.scripted || matches!(m, Mode::DryRun | Mode::Guide);
            with(item(*id, label), allowed, s.mode == *m, true)
        })
        .collect();
    let private = match &s.private_app {
        Some(app) => format!("Only {app} (Private mode)\u{2026}"),
        None => "Whole screen (change\u{2026})".to_string(),
    };
    let ask = if s.push_to_talk {
        "Ask JARVIS\u{2026}\tor hold Ctrl+Space"
    } else {
        "Ask JARVIS\u{2026}\tor say \"Jarvis\""
    };
    let mut out = vec![
        with(item(0, &s.status), false, false, false),
        MenuItem::Separator,
        with(item(cmd::ASK, ask), s.connected, false, false),
        with(item(cmd::STOP, "Stop\tEsc twice"), s.busy, false, false),
    ];
    if s.offline {
        out.push(item(cmd::RECONNECT, "Try connecting again"));
    }
    out.extend([
        MenuItem::Separator,
        MenuItem::Sub {
            label: "Mode".into(),
            items: modes,
        },
        item(cmd::PRIVATE, &private),
        with(item(cmd::SPEAK, "Speak replies aloud"), true, s.speak, false),
        MenuItem::Separator,
        item(cmd::KEYS, "Model and keys\u{2026}"),
        item(cmd::SETTINGS, "Settings\u{2026}"),
        item(cmd::LOG, "Open the brain's log"),
        item(cmd::UPDATES, "Check for updates\u{2026}"),
        with(item(cmd::LOGIN, "Start when I sign in"), true, s.start_at_login, false),
        item(cmd::SETUP, "Run setup again\u{2026}"),
        MenuItem::Separator,
        item(cmd::QUIT, "Quit JARVIS"),
    ]);
    out
}

fn clip(s: &str, n: usize) -> String {
    let s = s.trim();
    if s.chars().count() <= n {
        return s.to_string();
    }
    s.chars().take(n - 1).collect::<String>() + "\u{2026}"
}

/// The status line for a session note; None when the note does not change it.
pub fn status(n: &Note, push_to_talk: bool) -> Option<String> {
    Some(match n {
        Note::Connecting => "Connecting to the brain\u{2026}".into(),
        Note::Ready => format!("Ready: {}", crate::app_model::talk_hint_in_sentence(push_to_talk)),
        Note::Lost { .. } => "Lost the brain. Trying again\u{2026}".into(),
        Note::Unreachable(why) => format!("Not connected: {}", clip(why, 90)),
        Note::Listening(true) => "Listening\u{2026}".into(),
        Note::Task { state, title } if state == "done" => format!("Done: {title}"),
        Note::Task { state, title } if state == "stopped" => format!("Stopped: {title}"),
        Note::Task { title, .. } => format!("Working: {title}"),
        Note::Stopped => "Stopped. Ready again".into(),
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn state() -> MenuState {
        MenuState {
            status: "Ready: hold Ctrl+Space to talk".into(),
            connected: true,
            offline: false,
            busy: false,
            mode: Mode::DryRun,
            scripted: false,
            speak: false,
            private_app: None,
            start_at_login: false,
            onboarded: true,
            push_to_talk: true,
        }
    }

    fn find(items: &[MenuItem], want: u32) -> Option<MenuItem> {
        items.iter().find_map(|i| match i {
            MenuItem::Action { id, .. } if *id == want => Some(i.clone()),
            MenuItem::Sub { items, .. } => find(items, want),
            _ => None,
        })
    }

    fn enabled(items: &[MenuItem], id: u32) -> bool {
        matches!(find(items, id), Some(MenuItem::Action { enabled: true, .. }))
    }

    fn checked(items: &[MenuItem], id: u32) -> bool {
        matches!(find(items, id), Some(MenuItem::Action { checked: true, .. }))
    }

    #[test]
    fn the_menu_follows_the_state() {
        let m = menu(&state());
        assert!(enabled(&m, cmd::ASK));
        assert!(!enabled(&m, cmd::STOP), "nothing to stop");
        assert!(checked(&m, cmd::MODE_DRY_RUN) && !checked(&m, cmd::MODE_DRIVE));
        assert!(find(&m, cmd::RECONNECT).is_none());
        assert!(enabled(&m, cmd::UPDATES), "updates need no brain");
        let m = menu(&MenuState {
            busy: true,
            offline: true,
            connected: false,
            speak: true,
            mode: Mode::Drive,
            private_app: Some("notepad".into()),
            ..state()
        });
        assert!(enabled(&m, cmd::STOP));
        assert!(!enabled(&m, cmd::ASK));
        assert!(find(&m, cmd::RECONNECT).is_some());
        assert!(checked(&m, cmd::SPEAK) && checked(&m, cmd::MODE_DRIVE));
        let MenuItem::Action { label, .. } = find(&m, cmd::PRIVATE).unwrap() else {
            unreachable!()
        };
        assert_eq!(label, "Only notepad (Private mode)\u{2026}");
    }

    #[test]
    fn the_demo_model_offers_only_modes_that_never_act() {
        let m = menu(&MenuState {
            scripted: true,
            ..state()
        });
        assert!(enabled(&m, cmd::MODE_DRY_RUN) && enabled(&m, cmd::MODE_GUIDE));
        assert!(!enabled(&m, cmd::MODE_BACKGROUND) && !enabled(&m, cmd::MODE_DRIVE));
    }

    #[test]
    fn before_setup_there_is_only_setup_and_quit() {
        let m = menu(&MenuState {
            onboarded: false,
            ..state()
        });
        assert!(find(&m, cmd::SETUP).is_some() && find(&m, cmd::QUIT).is_some());
        assert!(find(&m, cmd::ASK).is_none() && find(&m, cmd::MODE_DRIVE).is_none());
        assert_eq!(mode_of(cmd::MODE_GUIDE), Some(Mode::Guide));
        assert_eq!(mode_of(cmd::QUIT), None);
    }

    #[test]
    fn the_status_line_says_what_the_session_is_doing() {
        assert_eq!(status(&Note::Ready, true).unwrap(), "Ready: hold Ctrl+Space to talk");
        assert_eq!(status(&Note::Ready, false).unwrap(), "Ready: say \"Jarvis\" to talk");
        assert_eq!(
            status(&Note::Unreachable("x".into()), true).unwrap(),
            "Not connected: x"
        );
        let long = status(&Note::Unreachable("y".repeat(200)), true).unwrap();
        assert_eq!(long.chars().count(), "Not connected: ".len() + 90);
        assert_eq!(
            status(
                &Note::Task {
                    state: "done".into(),
                    title: "Open notes".into()
                },
                true
            )
            .unwrap(),
            "Done: Open notes"
        );
        assert_eq!(status(&Note::Say("hi".into()), true), None);
    }
}
