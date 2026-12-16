//! The tray app's session: connected for as long as the app runs. Tasks come
//! from Ctrl+Space (voice) or the ask box (text); a risky step waits for the
//! user's answer; Esc twice or Stop ends the task and a fresh session starts;
//! a brain that goes away is retried at 0.5, 1, 2, 4 and 8 s, as the macOS app
//! does, then waits for the user to ask again.
//!
//! The UI never touches the session: it sends [`Request`]s and shows
//! [`Note`]s. The command-line runner (`runner.rs`) runs one task instead.

use std::sync::mpsc::{Receiver, RecvTimeoutError, TryRecvError};
use std::time::{Duration, Instant};

use crate::protocol::{BrainEvent, ConfirmRequest};
use crate::runner::{REFUSED, VoiceHooks, send_utterance};
use crate::session::Client;
use crate::transport::Transport;
use crate::voice::{MAX_TALK_S, Speaker, Talk};

/// From the UI to the session.
#[derive(Debug, Clone, PartialEq)]
pub enum Request {
    /// A typed task (the ask box).
    Text(String),
    /// The Stop button: as Esc twice.
    Stop,
    /// The user's answer to a [`Note::Confirm`].
    Confirm {
        id: String,
        approved: bool,
    },
    /// Read replies aloud, or not.
    SpeakReplies(bool),
    /// Connect again now: after "can't reach the brain", or new settings
    /// (mode, capture, keys) that only a new session picks up.
    Reconnect,
    Quit,
}

/// From the session to the UI.
#[derive(Debug, Clone, PartialEq)]
pub enum Note {
    Connecting,
    Ready,
    /// The brain is gone; the next try is in `retry_in`.
    Lost {
        why: String,
        retry_in: Duration,
    },
    /// Every try failed; nothing happens until [`Request::Reconnect`].
    Unreachable(String),
    /// The microphone is on (Ctrl+Space held) or off.
    Listening(bool),
    Label {
        label: String,
        detail: Option<String>,
    },
    Say(String),
    Task {
        state: String,
        title: String,
    },
    Error {
        code: String,
        message: String,
    },
    /// Ask the user; answer with [`Request::Confirm`]. Not answering counts as no.
    Confirm(ConfirmRequest),
    /// That confirmation is no longer waiting: close its prompt.
    ConfirmClosed(String),
    /// Esc twice or Stop: the task ended, nothing is held.
    Stopped,
}

/// Waits between tries when the brain cannot be reached.
pub const RETRIES: [Duration; 5] = [
    Duration::from_millis(500),
    Duration::from_secs(1),
    Duration::from_secs(2),
    Duration::from_secs(4),
    Duration::from_secs(8),
];

/// With no task and no talking for this long, the screen capture closes
/// (and the system's capture indicator with it) until the next request.
pub const IDLE_PAUSE: Duration = Duration::from_secs(5);

pub struct AppHooks<T: Transport> {
    /// Start the brain if it is not running, connect, and start a session
    /// with the current settings. Called again for every new session.
    pub connect: Box<dyn FnMut() -> Result<Client<T>, String>>,
    pub voice: Option<VoiceHooks>,
    pub speaker: Option<Box<dyn Speaker>>,
    pub speak_replies: bool,
    /// [`RETRIES`] and [`IDLE_PAUSE`]; shorter in tests.
    pub retries: Vec<Duration>,
    pub idle_pause: Duration,
}

impl<T: Transport> AppHooks<T> {
    /// No voice, no speaker, the usual waits.
    pub fn new(connect: Box<dyn FnMut() -> Result<Client<T>, String>>) -> Self {
        AppHooks {
            connect,
            voice: None,
            speaker: None,
            speak_replies: false,
            retries: RETRIES.to_vec(),
            idle_pause: IDLE_PAUSE,
        }
    }
}

/// How a session ended.
enum End {
    Quit,
    Stopped,
    Reconnect,
}

/// Run until [`Request::Quit`] or the UI goes away.
pub fn run_app<T: Transport>(mut hooks: AppHooks<T>, requests: &Receiver<Request>, mut notify: impl FnMut(Note)) {
    let mut tries = 0;
    loop {
        notify(Note::Connecting);
        let why = match (hooks.connect)() {
            Ok(mut c) => {
                tries = 0;
                notify(Note::Ready);
                let mut s = Serve::new(&c);
                let end = s.serve(&mut c, &mut hooks, requests, &mut notify);
                s.end(&mut c, &mut hooks, &mut notify, matches!(end, Ok(End::Stopped)));
                match end {
                    Ok(End::Quit) => return,
                    Ok(End::Stopped) => {
                        notify(Note::Stopped);
                        continue;
                    }
                    Ok(End::Reconnect) => continue,
                    Err(why) => why,
                }
            }
            Err(why) => why,
        };
        if tries < hooks.retries.len() {
            let wait = hooks.retries[tries];
            tries += 1;
            notify(Note::Lost { why, retry_in: wait });
            match offline(requests, Some(wait), &mut notify) {
                Offline::Quit => return,
                Offline::Reconnect => tries = 0,
                Offline::Waited => {}
            }
        } else {
            notify(Note::Unreachable(why));
            match offline(requests, None, &mut notify) {
                Offline::Quit => return,
                _ => tries = 0,
            }
        }
    }
}

enum Offline {
    Quit,
    Reconnect,
    Waited,
}

/// No session: wait `wait` (or until asked, with None) and answer requests
/// that cannot be done now.
fn offline(requests: &Receiver<Request>, wait: Option<Duration>, notify: &mut impl FnMut(Note)) -> Offline {
    let deadline = wait.map(|w| Instant::now() + w);
    loop {
        let r = match deadline {
            Some(d) => match requests.recv_timeout(d.saturating_duration_since(Instant::now())) {
                Ok(r) => r,
                Err(RecvTimeoutError::Timeout) => return Offline::Waited,
                Err(RecvTimeoutError::Disconnected) => return Offline::Quit,
            },
            None => match requests.recv() {
                Ok(r) => r,
                Err(_) => return Offline::Quit,
            },
        };
        match r {
            Request::Quit => return Offline::Quit,
            Request::Reconnect => return Offline::Reconnect,
            Request::Text(_) => notify(Note::Error {
                code: "offline".into(),
                message: "Not connected to the brain yet".into(),
            }),
            Request::Confirm { id, .. } => notify(Note::ConfirmClosed(id)),
            Request::Stop | Request::SpeakReplies(_) => {}
        }
    }
}

/// One session's loop state.
struct Serve {
    talking: bool,
    talk_since: Instant,
    /// A request is on its way or a task runs: frames go each second, and
    /// Esc twice and takeover are watched.
    busy: bool,
    /// A task began that this app did not ask for: send a frame now.
    frame_due: bool,
    last_frame: Instant,
    idle_since: Instant,
    paused: bool,
    shown_confirms: Vec<String>,
    said: usize,
}

impl Serve {
    fn new<T: Transport>(c: &Client<T>) -> Serve {
        let now = Instant::now();
        Serve {
            talking: false,
            talk_since: now,
            busy: false,
            frame_due: false,
            last_frame: now,
            idle_since: now,
            paused: false,
            shown_confirms: Vec::new(),
            said: c.said.len(),
        }
    }

    /// A fresh frame before the brain hears the request.
    fn wake<T: Transport>(&mut self, c: &mut Client<T>) -> Result<(), String> {
        self.paused = false;
        self.frame_due = false;
        self.last_frame = Instant::now();
        c.capture_once().map(|_| ())
    }

    fn serve<T: Transport>(
        &mut self,
        c: &mut Client<T>,
        hooks: &mut AppHooks<T>,
        requests: &Receiver<Request>,
        notify: &mut impl FnMut(Note),
    ) -> Result<End, String> {
        self.wake(c)?;
        loop {
            loop {
                match requests.try_recv() {
                    Ok(Request::Text(text)) => {
                        let text = text.trim();
                        if !text.is_empty() {
                            self.wake(c)?;
                            c.send_text(text)?;
                            self.busy = true;
                        }
                    }
                    Ok(Request::Stop) => c.user_stop()?,
                    Ok(Request::Confirm { id, approved }) => {
                        c.answer_confirm(&id, approved)?;
                        self.close_confirm(&id, notify);
                    }
                    Ok(Request::SpeakReplies(on)) => {
                        hooks.speak_replies = on;
                        if !on && let Some(s) = hooks.speaker.as_mut() {
                            s.stop();
                        }
                    }
                    Ok(Request::Reconnect) => return Ok(End::Reconnect),
                    Ok(Request::Quit) | Err(TryRecvError::Disconnected) => return Ok(End::Quit),
                    Err(TryRecvError::Empty) => break,
                }
            }
            // Esc twice and takeover are about a task: with none running, none
            // being asked for and no question waiting, the keys are the user's own.
            if self.busy || self.talking || !c.pending_confirms.is_empty() {
                c.poll_user()?;
            } else {
                c.skip_user_events();
            }
            if c.stopped() {
                return Ok(End::Stopped);
            }
            if let Some(voice) = hooks.voice.as_mut() {
                for t in (voice.talk)() {
                    match t {
                        Talk::Start if !self.talking => {
                            if let Some(s) = hooks.speaker.as_mut() {
                                s.stop(); // talking silences the reply
                            }
                            voice.mic.start()?;
                            self.talking = true;
                            self.talk_since = Instant::now();
                            notify(Note::Listening(true));
                            self.wake(c)?;
                        }
                        Talk::End if self.talking => {
                            self.talking = false;
                            notify(Note::Listening(false));
                            send_utterance(c, voice)?;
                            self.busy = true;
                        }
                        _ => {}
                    }
                }
                if self.talking {
                    let pcm = voice.mic.take()?;
                    c.send_audio(&pcm)?;
                    if self.talk_since.elapsed() > Duration::from_secs(MAX_TALK_S + 1) {
                        // The brain says it was too long; the microphone goes off now.
                        self.talking = false;
                        notify(Note::Listening(false));
                        send_utterance(c, voice)?;
                    }
                }
            }
            let wait = Duration::from_millis(if self.talking { 20 } else { 100 });
            let event = c.pump(wait)?;
            if let Some(event) = event {
                self.on_event(c, hooks, &event, notify);
            }
            if c.stopped() {
                return Ok(End::Stopped);
            }
            let now = Instant::now();
            if self.busy || self.talking {
                self.idle_since = now;
                if self.busy && (self.frame_due || now.duration_since(self.last_frame) >= Duration::from_secs(1)) {
                    self.wake(c)?;
                }
            } else if !self.paused && now.duration_since(self.idle_since) >= hooks.idle_pause {
                c.pause_capture();
                self.paused = true;
            }
        }
    }

    fn on_event<T: Transport>(
        &mut self,
        c: &Client<T>,
        hooks: &mut AppHooks<T>,
        event: &BrainEvent,
        notify: &mut impl FnMut(Note),
    ) {
        match event {
            BrainEvent::Label(l) => {
                let working = !matches!(l.label.as_str(), "Paused" | "Listening");
                // A task can come from elsewhere on this computer (the wake
                // word, an agent over MCP): it too needs a fresh frame, and
                // Esc twice must stop it.
                self.frame_due |= working && !self.busy;
                self.busy = working;
                notify(Note::Label {
                    label: l.label.clone(),
                    detail: l.detail.clone(),
                });
            }
            BrainEvent::Say(s) => {
                notify(Note::Say(s.text.clone()));
                if hooks.speak_replies
                    && let Some(sp) = hooks.speaker.as_mut()
                {
                    for line in &c.said[self.said..] {
                        sp.speak(line);
                    }
                }
                self.said = c.said.len();
            }
            BrainEvent::Error(e) => {
                if REFUSED.contains(&e.code.as_str()) {
                    self.busy = false; // the request never became a task
                }
                notify(Note::Error {
                    code: e.code.clone(),
                    message: e.message.clone(),
                });
            }
            BrainEvent::TaskUpdated(t) => {
                if matches!(t.state.as_str(), "done" | "stopped" | "failed") {
                    self.busy = false;
                }
                notify(Note::Task {
                    state: t.state.clone(),
                    title: t.title.clone(),
                });
            }
            // Only one the session is still waiting on: a stopped session has
            // already said no.
            BrainEvent::ConfirmRequest(r) if c.pending_confirms.iter().any(|p| p.confirm_id == r.confirm_id) => {
                self.shown_confirms.push(r.confirm_id.clone());
                notify(Note::Confirm(r.clone()));
            }
            _ => {}
        }
    }

    fn close_confirm(&mut self, id: &str, notify: &mut impl FnMut(Note)) {
        if let Some(i) = self.shown_confirms.iter().position(|s| s == id) {
            self.shown_confirms.remove(i);
            notify(Note::ConfirmClosed(id.to_string()));
        }
    }

    /// The session is over: microphone off, prompts closed, held input let
    /// go of; a stop also silences the voice.
    fn end<T: Transport>(
        &mut self,
        c: &mut Client<T>,
        hooks: &mut AppHooks<T>,
        notify: &mut impl FnMut(Note),
        stopped: bool,
    ) {
        if self.talking {
            if let Some(v) = hooks.voice.as_mut() {
                let _ = v.mic.stop();
            }
            self.talking = false;
            notify(Note::Listening(false));
        }
        for id in std::mem::take(&mut self.shown_confirms) {
            notify(Note::ConfirmClosed(id));
        }
        if stopped && let Some(s) = hooks.speaker.as_mut() {
            s.stop();
        }
        c.release_input();
    }
}
