//! The tray app's session loop against a scripted brain in memory, with the
//! fake OS backends, microphone and speaker. The script (the brain and the
//! user) runs on its own thread; the app runs on the test thread.

use std::cell::RefCell;
use std::rc::Rc;
use std::sync::mpsc::{Receiver, Sender, channel};
use std::time::{Duration, Instant};

use freefall_client_core::app::{AppHooks, Note, Request, run_app};
use freefall_client_core::fakes::{self, FakeHandles};
use freefall_client_core::runner::VoiceHooks;
use freefall_client_core::safety::{ConfirmPolicy, UserEvent, UserEventKind};
use freefall_client_core::transport::{Incoming, MemTransport, Transport, mem_pair};
use freefall_client_core::voice::Talk;
use freefall_client_core::{Client, ClientConfig};
use serde_json::{Value, json};

const T: Duration = Duration::from_secs(3);

/// The brain's end of one session.
struct Brain(MemTransport);

impl Brain {
    fn say(&mut self, kind: &str, data: Value) {
        let env = json!({"type": kind, "id": "evt_b", "session": "s_1", "ts": 1.0, "data": data});
        self.0.send_text(env.to_string()).unwrap();
    }

    /// The next event of `kind`, past frames, audio and frame metadata.
    fn expect(&mut self, kind: &str) -> Value {
        let deadline = Instant::now() + T;
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            match self.0.recv(left).unwrap() {
                Some(Incoming::Text(t)) => {
                    let v: Value = serde_json::from_str(&t).unwrap();
                    let k = v["type"].as_str().unwrap();
                    if k == kind {
                        return v["data"].clone();
                    }
                    assert!(
                        matches!(k, "media.frame.meta" | "client.state"),
                        "expected {kind}, got {k}: {}",
                        v["data"]
                    );
                }
                Some(Incoming::Binary(_)) => {}
                Some(Incoming::Closed) => panic!("closed while waiting for {kind}"),
                None => panic!("no {kind} from the app"),
            }
        }
    }
}

/// The brain and the user, as the script thread sees them.
struct Script {
    brains: Receiver<MemTransport>,
    notes: Receiver<Note>,
    requests: Sender<Request>,
    talk: Sender<Talk>,
    keys: Sender<UserEvent>,
}

impl Script {
    /// The next session the app starts, past its session.create.
    fn brain(&self) -> Brain {
        let mut b = Brain(self.brains.recv_timeout(T).expect("the app never connected"));
        b.expect("session.create");
        b
    }

    fn wait(&self, what: &str, f: impl Fn(&Note) -> bool) -> Note {
        let deadline = Instant::now() + T;
        loop {
            let left = deadline.saturating_duration_since(Instant::now());
            let n = self
                .notes
                .recv_timeout(left)
                .unwrap_or_else(|_| panic!("no note: {what}"));
            if f(&n) {
                return n;
            }
        }
    }

    fn ask(&self, r: Request) {
        self.requests.send(r).unwrap();
    }

    /// Quit, and keep every brain end alive until the app has: a brain that
    /// closes first would be a lost brain, not a quit.
    fn quit(&self) {
        self.ask(Request::Quit);
        while self.notes.recv().is_ok() {}
    }

    fn esc_twice(&self) {
        for t in [1.0, 1.1] {
            let e = UserEvent {
                kind: UserEventKind::KeyDown { escape: true },
                tag: 0,
                t,
            };
            self.keys.send(e).unwrap();
        }
    }
}

struct Run {
    notes: Vec<Note>,
    handles: Vec<FakeHandles>,
    mic: fakes::FakeMic,
    speaker: fakes::FakeSpeaker,
}

/// Run the app until the script says Quit. The first `failures` connects
/// fail; waits between tries are 1 ms; capture pauses after `idle_pause`.
fn run(failures: u32, idle_pause: Duration, script: impl FnOnce(Script) + Send + 'static) -> Run {
    let (brain_tx, brains) = channel();
    let (note_tx, notes) = channel();
    let (requests_tx, requests) = channel();
    let (talk_tx, talk_rx) = channel();
    let (keys_tx, keys_rx) = channel::<UserEvent>();
    let script_thread = std::thread::spawn(move || {
        script(Script {
            brains,
            notes,
            requests: requests_tx,
            talk: talk_tx,
            keys: keys_tx,
        })
    });

    let handles = Rc::new(RefCell::new(Vec::new()));
    let keys = Rc::new(keys_rx);
    let mut left = failures;
    let (h, k) = (handles.clone(), keys.clone());
    let connect = Box::new(move || -> Result<Client<MemTransport>, String> {
        if left > 0 {
            left -= 1;
            return Err("connection refused".into());
        }
        let (client_end, mut brain_end) = mem_pair();
        let created = json!({"type": "session.created", "id": "e", "session": "s_1", "ts": 0.0,
                             "data": {"session": "s_1", "brain": "freefall/test"}});
        brain_end.send_text(created.to_string()).unwrap();
        let mut cfg = ClientConfig::new("freefall-windows/0.1");
        cfg.confirm = ConfirmPolicy::Ask;
        let (backends, handles) = fakes::backends(None);
        h.borrow_mut().push(handles);
        let mut c = Client::new(cfg, client_end, backends);
        let keys = k.clone();
        c.set_user_monitor(Box::new(move || keys.try_iter().collect()));
        c.start(Duration::from_secs(1))?;
        brain_tx.send(brain_end).unwrap();
        Ok(c)
    });
    let mic = fakes::FakeMic::default();
    let speaker = fakes::FakeSpeaker::default();
    let mut hooks = AppHooks::new(connect);
    hooks.voice = Some(VoiceHooks {
        talk: Box::new(move || talk_rx.try_iter().collect()),
        mic: Box::new(mic.clone()),
    });
    hooks.speaker = Some(Box::new(speaker.clone()));
    hooks.speak_replies = true;
    hooks.retries = vec![Duration::from_millis(1); 5];
    hooks.idle_pause = idle_pause;

    let mut all = Vec::new();
    {
        // Dropped when the app returns: the script's `quit` sees the end.
        let note_tx = note_tx;
        run_app(hooks, &requests, |n| {
            all.push(n.clone());
            let _ = note_tx.send(n);
        });
    }
    script_thread.join().expect("the script failed");
    Run {
        notes: all,
        handles: handles.take(),
        mic,
        speaker,
    }
}

const LONG: Duration = Duration::from_secs(3600);

#[test]
fn a_typed_task_runs_and_a_risky_step_waits_for_the_user() {
    let r = run(0, LONG, |s| {
        let mut b = s.brain();
        s.wait("ready", |n| *n == Note::Ready);
        s.ask(Request::Text("  send the report to Sam  ".into()));
        assert_eq!(b.expect("input.text.append"), json!({"text": "send the report to Sam"}));
        b.say(
            "computer.label.updated",
            json!({"label": "Working", "detail": "Opening mail"}),
        );
        b.say(
            "confirm.request",
            json!({"confirm_id": "k1", "summary": "press return (send)", "countdown_s": 60}),
        );
        let Note::Confirm(c) = s.wait("confirm", |n| matches!(n, Note::Confirm(_))) else {
            unreachable!()
        };
        assert_eq!(c.summary, "press return (send)");
        s.ask(Request::Confirm {
            id: "k1".into(),
            approved: true,
        });
        assert_eq!(b.expect("confirm.reply"), json!({"confirm_id": "k1", "approved": true}));
        b.say("say", json!({"text": "Sent it."}));
        b.say(
            "task.updated",
            json!({"task_id": 1, "state": "done", "title": "Send the report"}),
        );
        s.wait("done", |n| matches!(n, Note::Task { state, .. } if state == "done"));
        s.ask(Request::Text("   ".into())); // blank: nothing is sent
        s.quit();
    });
    let expected = [
        Note::Connecting,
        Note::Ready,
        Note::Label {
            label: "Working".into(),
            detail: Some("Opening mail".into()),
        },
        Note::ConfirmClosed("k1".into()),
        Note::Say("Sent it.".into()),
        Note::Task {
            state: "done".into(),
            title: "Send the report".into(),
        },
    ];
    let shown: Vec<&Note> = r.notes.iter().filter(|n| !matches!(n, Note::Confirm(_))).collect();
    assert_eq!(shown, expected.iter().collect::<Vec<_>>());
    assert_eq!(*r.speaker.log.borrow(), ["speak: Sent it."]);
    assert_eq!(r.handles.len(), 1, "one session throughout");
}

#[test]
fn stop_and_esc_twice_say_no_to_the_waiting_step_and_a_fresh_session_starts() {
    for esc in [false, true] {
        let r = run(0, LONG, move |s| {
            let mut b = s.brain();
            b.say(
                "confirm.request",
                json!({"confirm_id": "k1", "summary": "delete the file", "countdown_s": 60}),
            );
            s.wait("confirm", |n| matches!(n, Note::Confirm(_)));
            if esc {
                s.esc_twice();
            } else {
                s.ask(Request::Stop);
            }
            assert_eq!(
                b.expect("confirm.reply"),
                json!({"confirm_id": "k1", "approved": false})
            );
            assert_eq!(b.expect("computer.input.nack")["scope"], json!("escape"));
            s.wait("stopped", |n| *n == Note::Stopped);
            let _second = s.brain();
            s.wait("ready again", |n| *n == Note::Ready);
            // Too late: the answer goes nowhere.
            s.ask(Request::Confirm {
                id: "k1".into(),
                approved: true,
            });
            s.quit();
        });
        let closed = r.notes.iter().position(|n| *n == Note::ConfirmClosed("k1".into()));
        let stopped = r.notes.iter().position(|n| *n == Note::Stopped);
        assert!(closed.unwrap() < stopped.unwrap(), "{:?}", r.notes);
        assert_eq!(r.handles.len(), 2);
        assert_eq!(*r.speaker.log.borrow(), ["stop"], "a stop silences the voice");
    }
}

#[test]
fn esc_twice_with_nothing_running_belongs_to_the_user() {
    let r = run(0, LONG, |s| {
        let mut b = s.brain();
        s.wait("ready", |n| *n == Note::Ready);
        s.esc_twice();
        // Two replies seen: the loop has looked at the keys since they were pressed.
        for text in ["one", "two"] {
            b.say("say", json!({ "text": text }));
            s.wait(text, |n| *n == Note::Say(text.into()));
        }
        // Still the same session.
        s.ask(Request::Text("open notes".into()));
        assert_eq!(b.expect("input.text.append"), json!({"text": "open notes"}));
        s.esc_twice();
        assert_eq!(b.expect("computer.input.nack")["scope"], json!("escape"));
        s.wait("stopped", |n| *n == Note::Stopped);
        let _second = s.brain();
        s.quit();
    });
    assert_eq!(r.notes.iter().filter(|n| **n == Note::Stopped).count(), 1);
    assert_eq!(r.handles.len(), 2);
}

/// The wake word and agents start tasks at the brain, not in the app.
#[test]
fn a_task_from_elsewhere_gets_a_fresh_frame_and_esc_twice_stops_it() {
    let r = run(0, Duration::from_millis(50), |s| {
        let mut b = s.brain();
        std::thread::sleep(Duration::from_millis(400)); // idle: the capture is paused
        b.say(
            "task.updated",
            json!({"task_id": "1", "title": "open notes", "state": "active"}),
        );
        b.say("computer.label.updated", json!({"label": "Thinking"}));
        // The frame at the start, then one well before the second is up.
        let asked = Instant::now();
        for _ in 0..2 {
            b.expect("media.frame.meta");
        }
        assert!(asked.elapsed() < Duration::from_millis(900), "{:?}", asked.elapsed());
        s.esc_twice();
        assert_eq!(b.expect("computer.input.nack")["scope"], json!("escape"));
        s.wait("stopped", |n| *n == Note::Stopped);
        let mut b = s.brain();
        // Over again: the keys are the user's own.
        b.say("computer.label.updated", json!({"label": "Thinking"}));
        b.say("computer.label.updated", json!({"label": "Listening"}));
        s.wait(
            "over",
            |n| matches!(n, Note::Label { label, .. } if label == "Listening"),
        );
        s.esc_twice();
        for text in ["one", "two"] {
            b.say("say", json!({ "text": text }));
            s.wait(text, |n| *n == Note::Say(text.into()));
        }
        s.quit();
    });
    assert_eq!(r.notes.iter().filter(|n| **n == Note::Stopped).count(), 1);
    assert_eq!(r.handles.len(), 2);
}

#[test]
fn a_brain_that_goes_away_is_tried_again_then_waits_for_the_user() {
    let r = run(6, LONG, |s| {
        for wait in 0..5 {
            s.wait("lost", |n| matches!(n, Note::Lost { .. }));
            let _ = wait;
        }
        s.wait("unreachable", |n| matches!(n, Note::Unreachable(_)));
        s.ask(Request::Text("open notes".into()));
        s.wait(
            "offline",
            |n| matches!(n, Note::Error { code, .. } if code == "offline"),
        );
        s.ask(Request::Reconnect);
        let b = s.brain();
        s.wait("ready", |n| *n == Note::Ready);
        drop(b); // the brain goes away mid-session
        s.wait("lost again", |n| matches!(n, Note::Lost { .. }));
        let _b = s.brain();
        s.wait("ready again", |n| *n == Note::Ready);
        s.quit();
    });
    let lost: Vec<Duration> = r
        .notes
        .iter()
        .filter_map(|n| match n {
            Note::Lost { retry_in, .. } => Some(*retry_in),
            _ => None,
        })
        .collect();
    assert_eq!(lost.len(), 6);
    assert!(r.notes.contains(&Note::Unreachable("connection refused".into())));
    assert_eq!(r.handles.len(), 2);
}

#[test]
fn push_to_talk_sends_what_was_said_and_the_reply_is_read_aloud() {
    let r = run(0, LONG, |s| {
        let mut b = s.brain();
        b.say("say", json!({"text": "Hello."}));
        s.wait("hello", |n| matches!(n, Note::Say(_)));
        s.talk.send(Talk::Start).unwrap();
        s.wait("listening", |n| *n == Note::Listening(true));
        std::thread::sleep(Duration::from_millis(100));
        s.talk.send(Talk::End).unwrap();
        s.wait("sent", |n| *n == Note::Listening(false));
        assert_eq!(b.expect("input.audio.end"), json!({}));
        s.ask(Request::SpeakReplies(false));
        // Requests are taken in order: once this one is sent, replies are off.
        s.ask(Request::Text("what now".into()));
        b.expect("input.text.append");
        b.say("say", json!({"text": "Not read."}));
        s.wait("not read", |n| *n == Note::Say("Not read.".into()));
        s.quit();
    });
    assert_eq!(
        *r.speaker.log.borrow(),
        ["speak: Hello.", "stop", "stop"],
        "talking cut the reply off, and so did turning replies off"
    );
    let log = r.mic.log.borrow();
    assert_eq!(log.first(), Some(&"start"));
    assert_eq!(log.last(), Some(&"stop"));
    assert!(!*r.mic.recording.borrow());
}

#[test]
fn quitting_while_talking_turns_the_microphone_off() {
    let r = run(0, LONG, |s| {
        let _b = s.brain();
        s.talk.send(Talk::Start).unwrap();
        s.wait("listening", |n| *n == Note::Listening(true));
        s.quit();
    });
    assert!(!*r.mic.recording.borrow());
    assert_eq!(r.notes.last(), Some(&Note::Listening(false)));
}

#[test]
fn an_idle_app_closes_its_capture_until_the_next_request() {
    let r = run(0, Duration::from_millis(50), |s| {
        let mut b = s.brain();
        std::thread::sleep(Duration::from_millis(400));
        s.ask(Request::Text("scroll down".into()));
        b.expect("input.text.append");
        s.quit();
    });
    let h = &r.handles[0];
    assert_eq!(*h.pauses.borrow(), 1, "paused once while idle");
    assert_eq!(
        *h.grabs.borrow(),
        2,
        "a frame at the start, and a fresh one with the request"
    );
}
