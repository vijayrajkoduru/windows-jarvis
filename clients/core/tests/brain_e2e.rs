//! The client against the real Python brain with the scripted fake model
//! (`fake:demo`), over a loopback WebSocket. Fake OS backends: nothing on
//! this machine is captured or touched.
//!
//! Runs when FREEFALL_PYTHON points at a Python with the brain installed
//! (`make test-clients` sets it); skipped otherwise.

use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use freefall_client_core::fakes;
use freefall_client_core::privacy::{AxNode, CaptureScope, TargetBinding};
use freefall_client_core::protocol::{BrainEvent, Mode};
use freefall_client_core::safety::ConfirmPolicy;
use freefall_client_core::transport::WsTransport;
use freefall_client_core::{Client, ClientConfig};

const APP: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};

struct FakeBrain {
    child: Child,
    url: String,
}

impl Drop for FakeBrain {
    fn drop(&mut self) {
        drop(self.child.stdin.take()); // the script exits when stdin closes
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if let Ok(Some(_)) = self.child.try_wait() {
                return;
            }
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

fn repo() -> PathBuf {
    // No canonicalize: on Windows it yields a \\?\ path some tools reject.
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..").join("..")
}

fn brain() -> Option<FakeBrain> {
    brain_with(&["--provider", "fake:demo"])
}

/// The brain with other options: another planner model (with no key in the
/// environment, a model that needs one makes the brain refuse every request:
/// missing_key), or `--drive-allowed`.
fn brain_with(options: &[&str]) -> Option<FakeBrain> {
    let Ok(python) = std::env::var("FREEFALL_PYTHON") else {
        eprintln!("skipped: set FREEFALL_PYTHON to a Python with the brain installed");
        return None;
    };
    let root = repo();
    let data = root.join(".scratch/fake-brain");
    std::fs::create_dir_all(&data).unwrap();
    let mut child = Command::new(python)
        .arg(root.join("clients/scripts/fake_brain.py"))
        .arg("--data-dir")
        .arg(&data)
        .args(options)
        .current_dir(&root)
        .env_remove("OPENAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("CLAUDE_API_KEY")
        .env_remove("GEMINI_API_KEY")
        .env_remove("OPENROUTER_API_KEY")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()
        .expect("start the fake brain");
    let mut line = String::new();
    BufReader::new(child.stdout.take().unwrap())
        .read_line(&mut line)
        .unwrap();
    let port = line
        .trim()
        .strip_prefix("PORT ")
        .unwrap_or_else(|| panic!("fake brain said {line:?}"));
    Some(FakeBrain {
        child,
        url: format!("ws://127.0.0.1:{port}/v1/session"),
    })
}

fn run_demo(c: &mut Client<WsTransport>) {
    c.capture_once().unwrap();
    c.send_text("show me a dry run").unwrap();
    let deadline = Instant::now() + Duration::from_secs(20);
    let mut last = Instant::now();
    while Instant::now() < deadline {
        if let Some(BrainEvent::TaskUpdated(t)) = c.pump(Duration::from_millis(100)).unwrap()
            && t.state == "done"
        {
            return;
        }
        if last.elapsed() > Duration::from_millis(500) {
            c.capture_once().unwrap();
            last = Instant::now();
        }
    }
    panic!("task did not finish: results {:?} log {:?}", c.results, c.log);
}

#[test]
fn dry_run_demo_with_the_real_brain_posts_nothing() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(None);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(ClientConfig::new("freefall-test/0.1"), t, backends);
    let created = c.start(Duration::from_secs(5)).unwrap();
    assert_eq!(created.brain, "freefall/0.2");
    run_demo(&mut c);
    let lines: Vec<&str> = c.results.iter().map(|r| r.cmd_id.as_str()).collect();
    assert!(c.results.len() >= 4, "{lines:?}");
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let click = c.results.iter().find(|r| {
        r.observed
            .as_ref()
            .is_some_and(|o| o["planned"].to_string().contains("mouse_down"))
    });
    assert!(click.is_some(), "the demo click was planned: {:?}", c.results);
    assert!(c.said.iter().any(|s| s.contains("dry run")), "{:?}", c.said);
    assert!(h.posted.borrow().is_empty(), "dry-run posts nothing");
}

#[test]
fn runner_distinguishes_a_connection_check_from_an_unfinished_request() {
    use freefall_client_core::runner::{Args, parse_args, run};

    let Some(b) = brain() else { return };
    let mut args = parse_args(&["--fake".into(), "--brain".into(), b.url.clone()]).unwrap();
    let request = |args: &Args| run("freefall-test/0.1", args, fakes::backends(None).0);
    args.seconds = 0;
    assert!(request(&args).is_ok());
    args.text = Some("show me a dry run".into());
    assert_eq!(request(&args).unwrap_err(), "timed out before the task ended");

    // A typed click has no pointer. The brain stops this instant task before it can act.
    args.text = Some("click".into());
    args.seconds = 5;
    // The reason comes with it, from the brain's error before the stop.
    let stopped = request(&args).unwrap_err();
    assert!(stopped.starts_with("task stopped"), "{stopped}");
}

#[test]
fn the_runner_ends_at_once_with_the_reason_when_the_brain_has_no_key() {
    use freefall_client_core::runner::{parse_args, run};

    // Before: the brain's missing_key error went only to the client's log and
    // the run waited out --seconds, then said "timed out". Now it ends at once.
    let Some(b) = brain_with(&["--provider", "anthropic:claude-sonnet-4-5"]) else {
        return;
    };
    // Not an instant command ("open notes" runs without a model): this needs the planner.
    let request = "compare the prices on this page and tell me the cheapest";
    let args: Vec<String> = ["--fake", "--brain", &b.url, "--text", request, "--seconds", "60"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let a = parse_args(&args).unwrap();
    let start = Instant::now();
    let err = run("freefall-test/0.1", &a, fakes::backends(None).0).unwrap_err();
    assert!(
        err.starts_with("the brain refused the request (missing_key): No key for Anthropic."),
        "{err}"
    );
    assert!(err.contains("ANTHROPIC_API_KEY"), "{err}");
    assert!(start.elapsed() < Duration::from_secs(15), "took {:?}", start.elapsed());
}

/// A drive run of an instant command: the brain runs "press tab" without a
/// model (a scripted model never acts outside dry-run, by design).
fn drive_args(url: &str) -> freefall_client_core::runner::Args {
    let args: Vec<String> = ["--fake", "--brain", url, "--mode", "drive", "--text", "press tab"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let mut a = freefall_client_core::runner::parse_args_with_drive(&args).unwrap();
    a.drive_consent = true; // what the binary sets after the user typed "drive"
    a.seconds = 20;
    a
}

#[test]
fn a_brain_that_does_not_allow_drive_says_where_to_allow_it() {
    use freefall_client_core::runner::run;

    let Some(b) = brain() else { return };
    let err = run("freefall-test/0.1", &drive_args(&b.url), fakes::backends(None).0).unwrap_err();
    assert!(err.contains("drive_allowed = true"), "{err}");
    assert!(err.contains("~/.config/freefall/config.toml"), "{err}");
}

#[test]
fn drive_runs_when_the_user_and_the_brain_allow_it() {
    use freefall_client_core::runner::run;

    let Some(b) = brain_with(&["--provider", "fake:demo", "--drive-allowed"]) else {
        return;
    };
    let (backends, h) = fakes::backends(None);
    let out = run("freefall-test/0.1", &drive_args(&b.url), backends).unwrap();
    assert!(out[0].starts_with("session s_"), "{out:?}");
    assert!(out.iter().any(|l| l.contains("ok=true press tab")), "{out:?}");
    let posted = h.posted.borrow();
    assert!(!posted.is_empty(), "drive input went to the fake backend: {out:?}");
    assert!(posted.iter().all(|(m, _)| *m == Mode::Drive), "{posted:?}");
}

#[test]
fn runner_takes_the_largest_seconds_without_overflowing() {
    // --seconds is a budget, not a deadline added to Instant::now().
    let Some(b) = brain() else { return };
    let args: Vec<String> = ["--fake", "--brain", &b.url, "--text", "show me a dry run"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let mut a = freefall_client_core::runner::parse_args(&args).unwrap();
    a.seconds = u64::MAX;
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
}

#[test]
fn the_binaries_runner_finishes_the_demo() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = freefall_client_core::runner::parse_args(&args).unwrap();
    let out = freefall_client_core::runner::run("freefall-test/0.1", &a, fakes::backends(None).0).unwrap();
    assert!(out[0].starts_with("session s_"), "{out:?}");
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");
    assert!(
        !out.iter().any(|l| l.contains("ok=false") || l.contains("timed out")),
        "{out:?}"
    );
}

#[test]
fn the_runner_stops_on_escape_twice_from_the_monitor() {
    let Some(b) = brain() else { return };
    let args: Vec<String> = [
        "--fake",
        "--brain",
        &b.url,
        "--text",
        "show me a dry run",
        "--seconds",
        "20",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let a = freefall_client_core::runner::parse_args(&args).unwrap();
    // The user presses Esc twice on the monitor's second poll.
    let mut polls = 0;
    let esc = |t| freefall_client_core::safety::UserEvent {
        kind: freefall_client_core::safety::UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    let hooks = freefall_client_core::runner::RunHooks {
        target: freefall_client_core::runner::FAKE_TARGET,
        user_events: Box::new(move || {
            polls += 1;
            if polls == 2 { vec![esc(1.0), esc(1.3)] } else { vec![] }
        }),
        ..freefall_client_core::runner::RunHooks::fake()
    };
    let out = freefall_client_core::runner::run_with("freefall-test/0.1", &a, fakes::backends(None).0, hooks).unwrap();
    assert!(out.iter().any(|l| l == "stopped: Esc pressed twice"), "{out:?}");
    assert!(!out.iter().any(|l| l.contains("timed out")), "{out:?}");
}

/// A voice run's hooks: Ctrl+Space goes down on the `start`th talk poll and
/// up on the `end`th; the user presses Esc twice on the `esc`th input poll.
fn voice_hooks(
    start: u32,
    end: u32,
    esc: Option<u32>,
) -> (
    freefall_client_core::runner::RunHooks,
    fakes::FakeMic,
    fakes::FakeSpeaker,
) {
    use freefall_client_core::runner::{RunHooks, VoiceHooks};
    use freefall_client_core::voice::Talk;

    let mic = fakes::FakeMic::default();
    let speaker = fakes::FakeSpeaker::default();
    let mut talk_polls = 0;
    let mut input_polls = 0;
    let key = |t| freefall_client_core::safety::UserEvent {
        kind: freefall_client_core::safety::UserEventKind::KeyDown { escape: true },
        tag: 0,
        t,
    };
    let hooks = RunHooks {
        user_events: Box::new(move || {
            input_polls += 1;
            if Some(input_polls) == esc {
                vec![key(1.0), key(1.3)]
            } else {
                vec![]
            }
        }),
        voice: Some(VoiceHooks {
            talk: Box::new(move || {
                talk_polls += 1;
                match talk_polls {
                    n if n == start => vec![Talk::Start],
                    n if n == end => vec![Talk::End],
                    _ => vec![],
                }
            }),
            mic: Box::new(mic.clone()),
        }),
        speaker: Some(Box::new(speaker.clone())),
        ..RunHooks::fake()
    };
    (hooks, mic, speaker)
}

fn voice_args(url: &str, seconds: &str) -> freefall_client_core::runner::Args {
    let args: Vec<String> = ["--fake", "--brain", url, "--voice", "--speak", "--seconds", seconds]
        .iter()
        .map(|s| s.to_string())
        .collect();
    freefall_client_core::runner::parse_args(&args).unwrap()
}

#[test]
fn a_voice_run_sends_what_was_said_and_reads_the_reply_aloud() {
    use freefall_client_core::runner::{TALK_HINT, run_with};

    // The fake brain transcribes any audio as "search" (stt fake:search)
    // and plans it with the scripted demo, in dry-run.
    let Some(b) = brain() else { return };
    let (hooks, mic, speaker) = voice_hooks(3, 15, None);
    let out = run_with(
        "freefall-test/0.1",
        &voice_args(&b.url, "8"),
        fakes::backends(None).0,
        hooks,
    )
    .unwrap();
    assert_eq!(out[1], TALK_HINT, "{out:?}");
    let listening = out.iter().position(|l| l == "listening").expect("listening");
    let sent = out.iter().position(|l| l == "sent").expect("sent");
    assert!(listening < sent, "{out:?}");
    assert!(out.iter().any(|l| l == "task done: search"), "{out:?}");
    assert!(out.iter().any(|l| l.starts_with("say: ")), "{out:?}");

    // The microphone recorded only between the talk keys, and is off.
    let log = mic.log.borrow();
    assert_eq!(log.first(), Some(&"start"), "{log:?}");
    assert_eq!(log.iter().filter(|l| **l == "start").count(), 1);
    assert_eq!(log.iter().filter(|l| **l == "stop").count(), 1);
    assert!(!*mic.recording.borrow());
    // Talking silenced the voice first; the reply was read aloud after.
    let spoken = speaker.log.borrow();
    assert_eq!(spoken.first().map(String::as_str), Some("stop"), "{spoken:?}");
    assert!(spoken.iter().any(|l| l.starts_with("speak: ")), "{spoken:?}");
}

#[test]
fn esc_twice_while_talking_ends_the_run_and_turns_the_microphone_off() {
    use freefall_client_core::runner::run_with;

    let Some(b) = brain() else { return };
    // Talking from the 2nd talk poll, never let go of; Esc twice on the 6th input poll.
    let (hooks, mic, speaker) = voice_hooks(2, u32::MAX, Some(6));
    let start = Instant::now();
    let out = run_with(
        "freefall-test/0.1",
        &voice_args(&b.url, "30"),
        fakes::backends(None).0,
        hooks,
    )
    .unwrap();
    assert!(start.elapsed() < Duration::from_secs(10), "{:?}", start.elapsed());
    assert!(out.iter().any(|l| l == "stopped: Esc pressed twice"), "{out:?}");
    assert!(
        !out.iter().any(|l| l == "sent"),
        "nothing was sent after the stop: {out:?}"
    );
    assert!(
        !*mic.recording.borrow(),
        "the microphone is off: {:?}",
        mic.log.borrow()
    );
    assert_eq!(speaker.log.borrow().last().map(String::as_str), Some("stop"));
}

#[test]
fn private_background_demo_with_the_real_brain_stays_on_the_target() {
    let Some(b) = brain() else { return };
    let (backends, h) = fakes::backends(Some(APP));
    h.tree.borrow_mut().push(AxNode {
        role: "button".into(),
        title: Some("Search".into()),
        enabled: true,
        owner: Some(APP),
        rect: [600, 300, 80, 30],
        ..Default::default()
    });
    // The text field the demo clicks before it types.
    h.tree.borrow_mut().push(AxNode {
        role: "field".into(),
        title: Some("Message".into()),
        enabled: true,
        owner: Some(APP),
        rect: [540, 340, 200, 40],
        ..Default::default()
    });
    let mut cfg = ClientConfig::new("freefall-test/0.1");
    cfg.mode = Mode::Background;
    cfg.scope = CaptureScope::Private {
        display: 1,
        binding: APP,
        name: "FixtureApp".into(),
    };
    // This client reports no keyboard focus and cannot approve (Deny). The
    // demo clicks the text field under (640, 360) and types a phrase with
    // spaces: the click names the focus (a "field"), so nothing asks.
    assert_eq!(cfg.confirm, ConfirmPolicy::Deny);
    let t = WsTransport::connect(&b.url, Duration::from_secs(5)).unwrap();
    let mut c = Client::new(cfg, t, backends);
    c.start(Duration::from_secs(5)).unwrap();
    run_demo(&mut c);
    assert!(!c.log.iter().any(|l| l.starts_with("confirm ")), "{:?}", c.log);
    assert!(c.results.iter().all(|r| r.ok), "{:?}", c.results);
    let posted = h.posted.borrow();
    assert!(!posted.is_empty(), "background input went to the fake target");
    assert!(posted.iter().all(|(m, _)| *m == Mode::Background));
    assert!(h.ax_reads.borrow().iter().all(|r| *r == APP));
    assert!(!c.log.iter().any(|l| l.starts_with("brain error")), "{:?}", c.log);
}
