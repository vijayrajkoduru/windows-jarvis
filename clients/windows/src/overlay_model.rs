//! What the on-screen pill says and when, and the pixels of the tray icon
//! and the pill's rounded shape. On any OS; `win::overlay` and `win::tray`
//! put them on screen. As on macOS: a state word with a dot (Listening,
//! Thinking, Working, Waiting for you, Stopped, Done, Error), Done, Stopped
//! and errors clearing after 4 s, and the brain's replies in a bubble for
//! 3 s plus 0.04 s a word.

use std::time::{Duration, Instant};

use freefall_client_core::app::Note;

#[derive(Clone, Debug, PartialEq)]
pub enum State {
    Hidden,
    Listening,
    Thinking,
    Working(Option<String>),
    Waiting,
    Stopped,
    Done,
    Error(String),
}

/// How long Done, Stopped and errors stay.
pub const RESET: Duration = Duration::from_secs(4);
const WORKING_CHARS: usize = 28;
const ERROR_CHARS: usize = 40;

pub fn bubble_time(text: &str) -> Duration {
    Duration::from_secs(3) + Duration::from_millis(40) * text.split_whitespace().count() as u32
}

fn clip(s: &str, n: usize) -> String {
    let s = s.trim();
    if s.chars().count() <= n {
        return s.to_string();
    }
    s.chars().take(n - 1).collect::<String>() + "\u{2026}"
}

#[derive(Clone, Debug, PartialEq)]
pub struct Pill {
    /// 0xRRGGBB
    pub dot: u32,
    pub text: String,
}

#[derive(Default)]
pub struct Overlay {
    state: Option<State>,
    reset_at: Option<Instant>,
    bubble: Option<(String, Instant)>,
}

impl Overlay {
    pub fn state(&self) -> &State {
        self.state.as_ref().unwrap_or(&State::Hidden)
    }

    fn set(&mut self, s: State, now: Instant) {
        self.reset_at = matches!(s, State::Done | State::Stopped | State::Error(_)).then_some(now + RESET);
        self.state = Some(s);
    }

    /// A note from the session. True when what is shown changed.
    pub fn on_note(&mut self, n: &Note, now: Instant) -> bool {
        let before = (self.state().clone(), self.bubble.clone());
        match n {
            Note::Listening(true) => self.set(State::Listening, now),
            Note::Listening(false) => self.set(State::Thinking, now),
            Note::Label { label, detail } => match label.as_str() {
                "Thinking" => self.set(State::Thinking, now),
                "Waiting for you" => self.set(State::Waiting, now),
                "Paused" => self.set(State::Stopped, now),
                // The task ended: a Done or Stopped stays its 4 s.
                "Listening" => {
                    if !matches!(
                        self.state(),
                        State::Done | State::Stopped | State::Error(_) | State::Listening
                    ) {
                        self.set(State::Hidden, now)
                    }
                }
                _ => self.set(State::Working(detail.as_deref().map(|d| clip(d, WORKING_CHARS))), now),
            },
            Note::Task { state, .. } => match state.as_str() {
                "done" => self.set(State::Done, now),
                "stopped" => self.set(State::Stopped, now),
                "failed" => self.set(State::Error("Failed".into()), now),
                _ => {}
            },
            Note::Error { message, .. } => self.set(State::Error(clip(message, ERROR_CHARS)), now),
            Note::Stopped => self.set(State::Stopped, now),
            Note::Confirm(_) => self.set(State::Waiting, now),
            Note::Say(text) => {
                let t = text.trim();
                if !t.is_empty() {
                    self.bubble = Some((t.to_string(), now + bubble_time(t)));
                }
            }
            Note::Lost { .. } | Note::Unreachable(_) => self.set(State::Hidden, now),
            Note::Connecting | Note::Ready | Note::ConfirmClosed(_) => {}
        }
        before != (self.state().clone(), self.bubble.clone())
    }

    /// Time passed: Done, Stopped and errors clear, the bubble goes.
    pub fn tick(&mut self, now: Instant) -> bool {
        let mut changed = false;
        if self.reset_at.is_some_and(|t| now >= t) {
            self.reset_at = None;
            self.state = Some(State::Hidden);
            changed = true;
        }
        if self.bubble.as_ref().is_some_and(|(_, until)| now >= *until) {
            self.bubble = None;
            changed = true;
        }
        changed
    }

    pub fn pill(&self) -> Option<Pill> {
        let (dot, text) = match self.state() {
            State::Hidden => return None,
            State::Listening => (0xE5484D, "Listening".to_string()),
            State::Thinking => (0x3E63DD, "Thinking".into()),
            State::Working(None) => (0xF76B15, "Working".into()),
            State::Working(Some(d)) => (0xF76B15, format!("Working: {d}")),
            State::Waiting => (0xFFC53D, "Waiting for you".into()),
            State::Stopped => (0x8B8D98, "Stopped".into()),
            State::Done => (0x30A46C, "Done".into()),
            State::Error(m) => (0xE5484D, m.clone()),
        };
        Some(Pill { dot, text })
    }

    pub fn bubble(&self) -> Option<&str> {
        self.bubble.as_ref().map(|(t, _)| t.as_str())
    }

    pub fn visible(&self) -> bool {
        self.pill().is_some() || self.bubble.is_some()
    }
}

/// Share of the pixel (x, y) inside a rounded rectangle `w` x `h` with
/// corner radius `r`, from 4x4 samples: 0 outside, 255 inside.
pub fn round_rect_alpha(x: u32, y: u32, w: u32, h: u32, r: f32) -> u8 {
    let mut hits = 0;
    for sy in 0..4 {
        for sx in 0..4 {
            let px = x as f32 + (sx as f32 + 0.5) / 4.0;
            let py = y as f32 + (sy as f32 + 0.5) / 4.0;
            let cx = px.clamp(r, w as f32 - r);
            let cy = py.clamp(r, h as f32 - r);
            if (px - cx).powi(2) + (py - cy).powi(2) <= r * r {
                hits += 1;
            }
        }
    }
    (hits * 255 / 16) as u8
}

/// The tray icon, `size` square, as premultiplied BGRA rows top down: a
/// blue drop, with an orange dot while Freefall listens or works, and grey
/// while it is not connected.
pub fn icon_bgra(size: u32, active: bool, connected: bool) -> Vec<u8> {
    let s = size as f32;
    let (cx, cy, r) = (s * 0.5, s * 0.62, s * 0.3);
    let tip = s * 0.08;
    let in_drop = |x: f32, y: f32| {
        if (x - cx).powi(2) + (y - cy).powi(2) <= r * r {
            return true;
        }
        // The point above the circle: inside the two tangents from the tip.
        if y < tip || y > cy {
            return false;
        }
        let d = cy - tip;
        let half = r * (y - tip) / d * (d / (d * d - r * r).sqrt()).min(1.6);
        (x - cx).abs() <= half.min(r)
    };
    let (dx, dy, dr) = (s * 0.78, s * 0.22, s * 0.18);
    let in_dot = |x: f32, y: f32| active && (x - dx).powi(2) + (y - dy).powi(2) <= dr * dr;
    let drop = if connected {
        [0xDD, 0x63, 0x3E]
    } else {
        [0x98, 0x8D, 0x8B]
    };
    let dot = [0x15, 0x6B, 0xF7];
    let mut out = Vec::with_capacity((size * size * 4) as usize);
    for y in 0..size {
        for x in 0..size {
            let (mut n_drop, mut n_dot) = (0u32, 0u32);
            for sy in 0..4 {
                for sx in 0..4 {
                    let px = x as f32 + (sx as f32 + 0.5) / 4.0;
                    let py = y as f32 + (sy as f32 + 0.5) / 4.0;
                    if in_dot(px, py) {
                        n_dot += 1;
                    } else if in_drop(px, py) {
                        n_drop += 1;
                    }
                }
            }
            let a = (n_drop + n_dot) * 255 / 16;
            let mix = |i: usize| ((drop[i] as u32 * n_drop + dot[i] as u32 * n_dot) * 255 / 16 / 255) as u8;
            out.extend([mix(0), mix(1), mix(2), a as u8]);
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use freefall_client_core::protocol::ConfirmRequest;

    fn label(l: &str, d: Option<&str>) -> Note {
        Note::Label {
            label: l.into(),
            detail: d.map(String::from),
        }
    }

    #[test]
    fn a_task_shows_its_state_then_clears() {
        let t0 = Instant::now();
        let mut o = Overlay::default();
        assert_eq!(o.pill(), None);
        assert!(o.on_note(&Note::Listening(true), t0));
        assert_eq!(o.pill().unwrap().text, "Listening");
        o.on_note(&Note::Listening(false), t0);
        assert_eq!(*o.state(), State::Thinking);
        o.on_note(&label("Working", Some("Opening the Downloads folder in Explorer")), t0);
        assert_eq!(o.pill().unwrap().text, "Working: Opening the Downloads folde\u{2026}");
        o.on_note(
            &Note::Confirm(ConfirmRequest {
                confirm_id: "k".into(),
                cmd_id: None,
                summary: "send".into(),
                countdown_s: 60.0,
            }),
            t0,
        );
        assert_eq!(*o.state(), State::Waiting);
        o.on_note(
            &Note::Task {
                state: "done".into(),
                title: "x".into(),
            },
            t0,
        );
        o.on_note(&label("Listening", None), t0);
        assert_eq!(*o.state(), State::Done, "Done stays its 4 s");
        assert!(!o.tick(t0 + Duration::from_secs(3)));
        assert!(o.tick(t0 + RESET));
        assert_eq!(o.pill(), None);
        assert!(!o.visible());
    }

    #[test]
    fn replies_show_for_a_while_and_errors_are_short() {
        let t0 = Instant::now();
        let mut o = Overlay::default();
        o.on_note(&Note::Say("I opened the file for you.".into()), t0);
        assert_eq!(o.bubble(), Some("I opened the file for you."));
        assert!(o.visible());
        assert!(!o.tick(t0 + Duration::from_secs(3)));
        assert!(o.tick(t0 + bubble_time("I opened the file for you.")));
        assert_eq!(o.bubble(), None);
        o.on_note(
            &Note::Error {
                code: "missing_key".into(),
                message: "No key for Anthropic. Add it in Models and keys, from the tray icon.".into(),
            },
            t0,
        );
        let text = o.pill().unwrap().text;
        assert_eq!(text.chars().count(), 40);
        assert!(text.ends_with('\u{2026}'));
        o.on_note(&Note::Stopped, t0);
        assert_eq!(o.pill().unwrap().text, "Stopped");
        o.on_note(&label("Thinking", None), t0);
        assert!(o.tick(t0 + RESET) || *o.state() == State::Thinking);
        assert_eq!(
            *o.state(),
            State::Thinking,
            "a new task is not cleared by the old reset"
        );
    }

    #[test]
    fn the_pill_has_round_ends() {
        assert_eq!(round_rect_alpha(0, 0, 100, 30, 15.0), 0, "the corner is outside");
        assert_eq!(round_rect_alpha(50, 15, 100, 30, 15.0), 255);
        let edge = round_rect_alpha(4, 4, 100, 30, 15.0);
        assert!(edge > 0 && edge < 255, "{edge}");
    }

    #[test]
    fn the_icon_is_a_drop_with_a_dot_when_active() {
        let px = |b: &[u8], size: u32, x: u32, y: u32| {
            let i = ((y * size + x) * 4) as usize;
            [b[i], b[i + 1], b[i + 2], b[i + 3]]
        };
        let idle = icon_bgra(32, false, true);
        assert_eq!(idle.len(), 32 * 32 * 4);
        assert_eq!(
            px(&idle, 32, 16, 20),
            [0xDD, 0x63, 0x3E, 255],
            "the drop's body is blue"
        );
        assert_eq!(px(&idle, 32, 0, 0)[3], 0, "the corners are clear");
        assert_eq!(px(&idle, 32, 25, 7)[3], 0, "no dot");
        let busy = icon_bgra(32, true, true);
        assert_eq!(px(&busy, 32, 25, 7), [0x15, 0x6B, 0xF7, 255], "an orange dot");
        let offline = icon_bgra(32, false, false);
        assert_eq!(px(&offline, 32, 16, 20), [0x98, 0x8D, 0x8B, 255]);
        // Premultiplied: no channel above alpha.
        assert!(busy.chunks(4).all(|p| p[0] <= p[3] && p[1] <= p[3] && p[2] <= p[3]));
    }
}
