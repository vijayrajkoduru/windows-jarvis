//! The app's small windows (setup, keys, the ask box, a confirmation) as
//! plain Win32 dialogs built from an in-memory template, so Windows gives
//! them keyboard navigation, Enter, Esc, the system font and DPI scaling for
//! free. This module lays a [`Form`] out and writes its DLGTEMPLATE, on any
//! OS; `win::forms` shows it.
//!
//! Units are dialog units (DLU): 4 across and 8 down are the average
//! character of the dialog's font (Segoe UI 9 pt).

/// Button ids Windows itself uses: Enter (the default button) and Esc.
pub const IDOK: u16 = 1;
pub const IDCANCEL: u16 = 2;
/// The id a form's handler sees when its countdown ran out.
pub const TIMED_OUT: u16 = 0x7FF0;

#[derive(Clone, Debug, PartialEq)]
pub enum Field {
    /// A paragraph; it wraps.
    Text(String),
    /// A one-line text box with a label above it. `secret`: shown as dots.
    Input {
        id: u16,
        label: String,
        value: String,
        secret: bool,
    },
    /// A drop-down list with a label above it.
    Choice {
        id: u16,
        label: String,
        options: Vec<String>,
        selected: usize,
    },
    Check {
        id: u16,
        label: String,
        checked: bool,
    },
    /// Two lines the form's handler writes to (a check's result, a countdown).
    Status {
        id: u16,
        text: String,
    },
}

#[derive(Clone, Debug, PartialEq)]
pub struct Button {
    pub id: u16,
    pub label: String,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Form {
    pub title: String,
    pub fields: Vec<Field>,
    /// Right to left on screen is last to first; `default` is pressed by Enter.
    pub buttons: Vec<Button>,
    pub default: u16,
    /// Above every other window (a confirmation).
    pub topmost: bool,
    /// Seconds until the form closes by itself with [`TIMED_OUT`].
    pub countdown: Option<u32>,
}

impl Form {
    pub fn new(title: &str) -> Form {
        Form {
            title: title.into(),
            fields: Vec::new(),
            buttons: Vec::new(),
            default: IDOK,
            topmost: false,
            countdown: None,
        }
    }

    pub fn text(mut self, t: &str) -> Form {
        self.fields.push(Field::Text(t.into()));
        self
    }

    pub fn input(mut self, id: u16, label: &str, value: &str, secret: bool) -> Form {
        self.fields.push(Field::Input {
            id,
            label: label.into(),
            value: value.into(),
            secret,
        });
        self
    }

    pub fn choice(mut self, id: u16, label: &str, options: &[&str], selected: usize) -> Form {
        self.fields.push(Field::Choice {
            id,
            label: label.into(),
            options: options.iter().map(|o| o.to_string()).collect(),
            selected: selected.min(options.len().saturating_sub(1)),
        });
        self
    }

    pub fn check(mut self, id: u16, label: &str, checked: bool) -> Form {
        self.fields.push(Field::Check {
            id,
            label: label.into(),
            checked,
        });
        self
    }

    pub fn status(mut self, id: u16, text: &str) -> Form {
        self.fields.push(Field::Status { id, text: text.into() });
        self
    }

    /// The first button added is the default unless `default` says otherwise.
    pub fn button(mut self, id: u16, label: &str) -> Form {
        if self.buttons.is_empty() {
            self.default = id;
        }
        self.buttons.push(Button {
            id,
            label: label.into(),
        });
        self
    }
}

/// Where each control goes, in DLU.
#[derive(Clone, Debug, PartialEq)]
pub struct Control {
    /// Windows' predefined class atom: 0x80 button, 0x81 edit, 0x82 static, 0x85 combobox.
    pub class: u16,
    pub style: u32,
    pub id: u16,
    pub rect: [i16; 4],
    pub text: String,
}

pub const WIDTH: i16 = 280;
const MARGIN: i16 = 10;
const GAP: i16 = 6;
const LINE: i16 = 9;
const BUTTON_W: i16 = 70;
const BUTTON_H: i16 = 15;
/// Average characters per line of a paragraph (a little under the 4 DLU average).
const CHARS_PER_LINE: usize = ((WIDTH - 2 * MARGIN) / 4) as usize - 6;

const WS_CHILD: u32 = 0x4000_0000;
const WS_VISIBLE: u32 = 0x1000_0000;
const WS_TABSTOP: u32 = 0x0001_0000;
const WS_BORDER: u32 = 0x0080_0000;
const WS_VSCROLL: u32 = 0x0020_0000;
const WS_GROUP: u32 = 0x0002_0000;
const ES_AUTOHSCROLL: u32 = 0x0080;
const ES_PASSWORD: u32 = 0x0020;
const CBS_DROPDOWNLIST: u32 = 0x0003;
const BS_PUSHBUTTON: u32 = 0x0000;
const BS_DEFPUSHBUTTON: u32 = 0x0001;
const BS_AUTOCHECKBOX: u32 = 0x0003;
const SS_LEFT: u32 = 0x0000;
const SS_NOPREFIX: u32 = 0x0080;

pub const DS_SETFONT: u32 = 0x40;
pub const DS_MODALFRAME: u32 = 0x80;
pub const DS_CENTER: u32 = 0x0800;
pub const WS_POPUP: u32 = 0x8000_0000;
pub const WS_CAPTION: u32 = 0x00C0_0000;
pub const WS_SYSMENU: u32 = 0x0008_0000;
pub const WS_EX_TOPMOST: u32 = 0x0008;
pub const WS_EX_APPWINDOW: u32 = 0x0004_0000;

pub const BUTTON: u16 = 0x80;
pub const EDIT: u16 = 0x81;
pub const STATIC: u16 = 0x82;
pub const COMBOBOX: u16 = 0x85;

/// Lines a paragraph takes: its own line breaks, and wrapping at about
/// `CHARS_PER_LINE` characters on word boundaries.
pub fn lines(text: &str) -> i16 {
    text.split('\n')
        .map(|para| {
            let mut lines = 1;
            let mut used = 0;
            for word in para.split(' ') {
                let w = word.chars().count();
                if used > 0 && used + 1 + w > CHARS_PER_LINE {
                    lines += 1;
                    used = w;
                } else {
                    used += if used > 0 { w + 1 } else { w };
                }
            }
            lines
        })
        .sum::<i16>()
        .max(1)
}

/// The confirmation form's controls.
pub const CONFIRM_STATUS: u16 = 104;
pub const ALLOW: u16 = 202;
pub const DENY: u16 = 203;

/// Seconds the user has to answer a risky step: the brain's countdown or
/// the user's setting, whichever is shorter, and at least one.
pub fn confirm_seconds(brain: f64, setting: u32) -> u32 {
    // NaN and negatives become 1; a huge countdown stops at the setting.
    (brain.ceil().max(1.0) as u32).min(setting).max(1)
}

/// "Freefall asks first": a risky step waits for Allow. "Don't allow" is
/// the default button (Enter), and no answer in time is no.
pub fn confirm_form(summary: &str, seconds: u32) -> Form {
    let mut form = Form::new("Freefall asks first")
        .text(&format!("Freefall wants to: {}", summary.trim()))
        .text("Allow only if this is what you asked for.")
        .status(CONFIRM_STATUS, "")
        .button(DENY, "Don't allow")
        .button(ALLOW, "Allow");
    form.topmost = true;
    form.countdown = Some(seconds.max(1));
    form
}

/// Wide enough for its label: about 4 dialog units a character, plus room
/// for the button's own edges.
fn button_width(label: &str) -> i16 {
    let chars = label.chars().count().min(40) as i16;
    (chars * 4 + 16).max(BUTTON_W)
}

/// Every control, top to bottom, then the buttons in a row at the bottom
/// right; and the dialog's height.
pub fn layout(form: &Form) -> (Vec<Control>, i16) {
    let inner = WIDTH - 2 * MARGIN;
    let mut y = MARGIN;
    let mut out = Vec::new();
    let label = |out: &mut Vec<Control>, y: &mut i16, text: &str| {
        out.push(Control {
            class: STATIC,
            style: WS_CHILD | WS_VISIBLE | SS_LEFT | SS_NOPREFIX,
            id: 0xFFFF,
            rect: [MARGIN, *y, inner, LINE],
            text: text.into(),
        });
        *y += LINE + 1;
    };
    for f in &form.fields {
        match f {
            Field::Text(t) => {
                let h = lines(t) * LINE;
                out.push(Control {
                    class: STATIC,
                    style: WS_CHILD | WS_VISIBLE | SS_LEFT | SS_NOPREFIX,
                    id: 0xFFFF,
                    rect: [MARGIN, y, inner, h],
                    text: t.clone(),
                });
                y += h + GAP;
            }
            Field::Input {
                id, label: l, secret, ..
            } => {
                label(&mut out, &mut y, l);
                let mut style = WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_BORDER | ES_AUTOHSCROLL;
                if *secret {
                    style |= ES_PASSWORD;
                }
                out.push(Control {
                    class: EDIT,
                    style,
                    id: *id,
                    rect: [MARGIN, y, inner, 13],
                    text: String::new(),
                });
                y += 13 + GAP;
            }
            Field::Choice { id, label: l, .. } => {
                label(&mut out, &mut y, l);
                out.push(Control {
                    class: COMBOBOX,
                    style: WS_CHILD | WS_VISIBLE | WS_TABSTOP | WS_VSCROLL | CBS_DROPDOWNLIST,
                    id: *id,
                    // The height is the open list's.
                    rect: [MARGIN, y, inner, 120],
                    text: String::new(),
                });
                y += 14 + GAP;
            }
            Field::Check { id, label: l, .. } => {
                out.push(Control {
                    class: BUTTON,
                    style: WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_AUTOCHECKBOX,
                    id: *id,
                    rect: [MARGIN, y, inner, 11],
                    text: l.clone(),
                });
                y += 11 + GAP / 2;
            }
            Field::Status { id, text } => {
                out.push(Control {
                    class: STATIC,
                    style: WS_CHILD | WS_VISIBLE | SS_LEFT | SS_NOPREFIX,
                    id: *id,
                    rect: [MARGIN, y, inner, 2 * LINE],
                    text: text.clone(),
                });
                y += 2 * LINE + GAP;
            }
        }
    }
    y += GAP;
    let n = form.buttons.len() as i16;
    let widths: Vec<i16> = form.buttons.iter().map(|b| button_width(&b.label)).collect();
    let mut x = WIDTH - MARGIN - widths.iter().sum::<i16>() - (n - 1).max(0) * GAP;
    for (i, b) in form.buttons.iter().enumerate() {
        let mut style = WS_CHILD | WS_VISIBLE | WS_TABSTOP;
        style |= if b.id == form.default {
            BS_DEFPUSHBUTTON
        } else {
            BS_PUSHBUTTON
        };
        if i == 0 {
            style |= WS_GROUP;
        }
        out.push(Control {
            class: BUTTON,
            style,
            id: b.id,
            rect: [x, y, widths[i], BUTTON_H],
            text: b.label.clone(),
        });
        x += widths[i] + GAP;
    }
    (out, y + BUTTON_H + MARGIN)
}

fn push_str(out: &mut Vec<u16>, s: &str) {
    out.extend(s.encode_utf16());
    out.push(0);
}

fn push_u32(out: &mut Vec<u16>, v: u32) {
    out.push(v as u16);
    out.push((v >> 16) as u16);
}

/// The DLGTEMPLATE and its DLGITEMTEMPLATEs, as the u16 words Windows reads
/// (each item starts on a 4-byte boundary).
pub fn template(form: &Form) -> Vec<u16> {
    let (controls, height) = layout(form);
    let mut t = Vec::new();
    push_u32(
        &mut t,
        DS_SETFONT | DS_MODALFRAME | DS_CENTER | WS_POPUP | WS_CAPTION | WS_SYSMENU,
    );
    let ex = WS_EX_APPWINDOW | if form.topmost { WS_EX_TOPMOST } else { 0 };
    push_u32(&mut t, ex);
    t.push(controls.len() as u16);
    for v in [0i16, 0, WIDTH, height] {
        t.push(v as u16);
    }
    t.push(0); // no menu
    t.push(0); // the standard dialog class
    push_str(&mut t, &form.title);
    t.push(9); // point size
    push_str(&mut t, "Segoe UI");
    for c in controls {
        if t.len() % 2 == 1 {
            t.push(0);
        }
        push_u32(&mut t, c.style);
        push_u32(&mut t, 0);
        for v in c.rect {
            t.push(v as u16);
        }
        t.push(c.id);
        t.push(0xFFFF);
        t.push(c.class);
        push_str(&mut t, &c.text);
        t.push(0); // no creation data
    }
    t
}

#[cfg(test)]
mod tests {
    use super::*;

    fn form() -> Form {
        Form::new("Set up Freefall")
            .text("Hold Ctrl+Space and say what to do.")
            .choice(10, "Model provider", &["OpenAI", "Anthropic"], 1)
            .input(11, "API key", "", true)
            .check(12, "Speak replies aloud", false)
            .status(13, "")
            .button(IDOK, "Next")
            .button(IDCANCEL, "Cancel")
    }

    #[test]
    fn paragraphs_wrap_on_words() {
        assert_eq!(lines("short"), 1);
        assert_eq!(lines("a\nb\nc"), 3);
        let long = "word ".repeat(40);
        assert!(lines(&long) >= 3, "{}", lines(&long));
        assert_eq!(lines(""), 1);
    }

    #[test]
    fn a_risky_step_waits_the_shorter_time_and_defaults_to_no() {
        assert_eq!(confirm_seconds(60.0, 10), 10);
        assert_eq!(confirm_seconds(2.2, 10), 3);
        assert_eq!(confirm_seconds(0.0, 10), 1);
        assert_eq!(confirm_seconds(f64::NAN, 10), 1);
        assert_eq!(confirm_seconds(f64::INFINITY, 30), 30);
        assert_eq!(confirm_seconds(-5.0, 10), 1);
        let f = confirm_form("  press Return (send)  ", 5);
        assert_eq!(f.default, DENY, "Enter is Don't allow");
        assert!(f.topmost);
        assert_eq!(f.countdown, Some(5));
        assert!(matches!(&f.fields[0], Field::Text(t) if t == "Freefall wants to: press Return (send)"));
        assert_eq!(confirm_form("x", 0).countdown, Some(1));
    }

    #[test]
    fn controls_stack_down_and_buttons_sit_bottom_right() {
        let f = form();
        let (controls, height) = layout(&f);
        let tops: Vec<i16> = controls.iter().map(|c| c.rect[1]).collect();
        let buttons = &controls[controls.len() - 2..];
        assert!(tops[..tops.len() - 2].windows(2).all(|w| w[0] <= w[1]), "{tops:?}");
        assert_eq!(buttons[0].text, "Next");
        assert_eq!(
            buttons[0].style & BS_DEFPUSHBUTTON,
            BS_DEFPUSHBUTTON,
            "the first button is the default"
        );
        assert_eq!(buttons[1].style & BS_DEFPUSHBUTTON, 0);
        let right = buttons[1].rect[0] + buttons[1].rect[2];
        assert_eq!(right, WIDTH - 10);
        assert!(buttons[0].rect[1] + BUTTON_H < height);
        let wide = Form::new("t")
            .button(1, "Check and save")
            .button(2, "Save without checking")
            .button(3, "Cancel");
        let (c, _) = layout(&wide);
        assert!(c[1].rect[2] > BUTTON_W, "a long label gets a wider button");
        assert_eq!(c[2].rect[0] + c[2].rect[2], WIDTH - MARGIN);
        assert!(c[0].rect[0] >= MARGIN, "the row fits in the form");
        let key = controls.iter().find(|c| c.id == 11).unwrap();
        assert_eq!(key.class, EDIT);
        assert_eq!(key.style & ES_PASSWORD, ES_PASSWORD, "a key is shown as dots");
        let more = Form {
            fields: vec![Field::Text("x ".repeat(200))],
            ..f.clone()
        };
        assert!(layout(&more).1 > layout(&Form { fields: vec![], ..f }).1);
    }

    #[test]
    fn the_template_is_what_windows_reads() {
        let f = Form {
            topmost: true,
            ..form()
        };
        let t = template(&f);
        let (controls, height) = layout(&f);
        let style = t[0] as u32 | (t[1] as u32) << 16;
        assert_eq!(style & DS_SETFONT, DS_SETFONT);
        let ex = t[2] as u32 | (t[3] as u32) << 16;
        assert_eq!(ex & WS_EX_TOPMOST, WS_EX_TOPMOST);
        assert_eq!(t[4] as usize, controls.len());
        assert_eq!(t[8] as i16, height);
        // Title, then the font.
        let title: Vec<u16> = "Set up Freefall".encode_utf16().collect();
        assert_eq!(&t[11..11 + title.len()], &title[..]);
        assert_eq!(t[11 + title.len()], 0);
        assert_eq!(t[12 + title.len()], 9);
        // Every item starts on a DWORD boundary with its class atom after the id.
        let mut i = 12 + title.len() + 1 + "Segoe UI".len() + 1;
        for c in &controls {
            if i % 2 == 1 {
                assert_eq!(t[i], 0);
                i += 1;
            }
            assert_eq!(i % 2, 0);
            assert_eq!(t[i] as u32 | (t[i + 1] as u32) << 16, c.style);
            assert_eq!(t[i + 8], c.id);
            assert_eq!(t[i + 9], 0xFFFF);
            assert_eq!(t[i + 10], c.class);
            i += 11 + c.text.encode_utf16().count() + 1 + 1;
        }
        assert_eq!(i, t.len());
    }
}
