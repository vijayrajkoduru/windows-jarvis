//! The command line both client binaries share.
//!
//! ```text
//! freefall-windows --fake [--brain ws://127.0.0.1:8765/v1/session] [--text "..."]
//!                  [--mode dry-run|background|drive] [--private NAME] [--seconds N]
//! ```
//!
//! Dry-run is the default. `--fake` uses the fake backends (fixture frame,
//! scripted accessibility tree, input recorder): nothing on this machine is
//! captured or touched. Without `--fake` the OS backends are used once they
//! exist. A headless client denies every confirmation.

use std::time::{Duration, Instant};

use crate::backend::Backends;
use crate::fakes;
use crate::privacy::{CaptureScope, TargetBinding, private_display};
use crate::protocol::{BrainEvent, DEFAULT_BRAIN_URL, Mode};
use crate::session::{Client, ClientConfig, UserMonitor};
use crate::transport::{Transport, WsTransport};
use crate::voice::{MAX_TALK_S, Microphone, Speaker, Talk};

#[derive(Debug, Clone, PartialEq)]
pub struct Args {
    pub brain: String,
    pub text: Option<String>,
    pub mode: Mode,
    pub private: Option<String>,
    pub fake: bool,
    pub seconds: u64,
    /// The user allowed drive mode for this run ([`ask_drive_consent`]).
    /// Never set from the command line.
    pub drive_consent: bool,
    /// `--voice`: hold Ctrl+Space to talk, request after request, until Esc
    /// twice (or `--seconds`, when given).
    pub voice: bool,
    /// `--speak`: read `say` lines aloud with the system voice.
    pub speak: bool,
}

/// The arguments of a client that has no drive consent step: `--mode drive`
/// is refused.
pub fn parse_args(args: &[String]) -> Result<Args, String> {
    parse(args, false)
}

/// The arguments of a client that asks for drive consent itself
/// ([`ask_drive_consent`]) before it runs: `--mode drive` is accepted, and
/// the run still refuses it until `drive_consent` is set.
pub fn parse_args_with_drive(args: &[String]) -> Result<Args, String> {
    parse(args, true)
}

fn parse(args: &[String], drive_asks: bool) -> Result<Args, String> {
    let mut a = Args {
        brain: DEFAULT_BRAIN_URL.into(),
        text: None,
        mode: Mode::DryRun,
        private: None,
        fake: false,
        seconds: 30,
        drive_consent: false,
        voice: false,
        speak: false,
    };
    let mut seconds_given = false;
    let mut it = args.iter();
    while let Some(flag) = it.next() {
        let mut value = || it.next().cloned().ok_or(format!("{flag} needs a value"));
        match flag.as_str() {
            "--brain" => a.brain = value()?,
            "--text" => a.text = Some(value()?),
            "--mode" => a.mode = Mode::parse(&value()?).ok_or("mode is dry-run, background, guide or drive")?,
            "--private" => a.private = Some(value()?),
            "--seconds" => {
                a.seconds = value()?.parse().map_err(|_| "seconds must be a number")?;
                seconds_given = true;
            }
            "--fake" => a.fake = true,
            "--voice" => a.voice = true,
            "--speak" => a.speak = true,
            "--help" | "-h" => return Err(USAGE.into()),
            other => return Err(format!("unknown argument {other}\n{USAGE}")),
        }
    }
    // Drive needs a consent step. The Windows binary has one (it asks in the
    // terminal, ask_drive_consent); the Linux binary does not yet, so it
    // keeps refusing drive. On a real Windows desktop so far: held keys left
    // out of the modifier guard and let go of (release_all), and drive points
    // refused outside the target in Private mode (e2e_windows.rs). Takeover
    // and Esc twice during a real drive batch are tested with fakes.
    if a.mode == Mode::Drive && !drive_asks {
        return Err("drive mode needs a consent step, which this client does not have".into());
    }
    if a.text.as_ref().is_some_and(|text| text.trim().is_empty()) {
        return Err("--text needs a non-empty request".into());
    }
    if a.voice && a.text.is_some() {
        return Err("--voice and --text: pick one (with --voice you say the requests)".into());
    }
    if a.voice && !seconds_given {
        a.seconds = u64::MAX; // a voice run lasts until Esc twice
    }
    Ok(a)
}

pub const USAGE: &str = "usage: --fake [--brain URL] [--text TEXT | --voice] [--speak] \
                         [--mode dry-run|background|guide] [--private NAME] [--seconds N]";

/// What drive mode does, shown before the user is asked to allow it.
pub const DRIVE_NOTICE: &str = "\
Drive mode moves your real mouse and types on your real keyboard, in the apps on this screen
(only on the app's own windows with --private), until this run ends.
Every line still goes through the safety check. A line it would ask you about is refused:
this client cannot ask while it runs.
Press Esc twice to stop everything. Moving the mouse or typing yourself takes over.";

/// The word the user types to allow drive mode for one run.
pub const DRIVE_WORD: &str = "drive";

/// Ask the user to allow drive mode for this run: show [`DRIVE_NOTICE`] on
/// `out` and read one line from `input`. Allowed only when the user typed
/// [`DRIVE_WORD`] in a terminal: never from a script, a pipe or a file, so a
/// program cannot answer for them.
pub fn ask_drive_consent(
    terminal: bool,
    input: &mut dyn std::io::BufRead,
    out: &mut dyn std::io::Write,
) -> Result<(), String> {
    if !terminal {
        return Err("drive mode asks you first, in a terminal; it cannot be allowed from a script or a pipe".into());
    }
    let ask = format!("{DRIVE_NOTICE}\nType {DRIVE_WORD} to allow it for this run: ");
    out.write_all(ask.as_bytes())
        .and_then(|_| out.flush())
        .map_err(|e| format!("drive consent: {e}"))?;
    let mut answer = String::new();
    input
        .read_line(&mut answer)
        .map_err(|e| format!("drive consent: {e}"))?;
    if answer.trim().eq_ignore_ascii_case(DRIVE_WORD) {
        Ok(())
    } else {
        Err("drive mode not allowed: nothing runs".into())
    }
}

/// Why a brain refused a drive session, and where the user allows it.
const DRIVE_REFUSED_HINT: &str = "the brain gives drive mode only to the app that started it, \
or to other clients when drive_allowed = true is in your Freefall config \
(~/.config/freefall/config.toml); dry-run, background and guide need neither";

/// The fake app instance `--private` binds to in fake runs.
pub const FAKE_TARGET: TargetBinding = TargetBinding {
    pid: 4242,
    start_time: 1,
};
const TASK_TIMEOUT: &str = "timed out before the task ended";

/// The binaries' exit code for a run: 0 when the task finished (or there was
/// no task, only a connection check), 1 with the reason on stderr otherwise.
/// Lines already went to stdout, so a failed task still shows its results.
pub fn exit_code(result: Result<(), String>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(e) => {
            eprintln!("error: {e}");
            1
        }
    }
}

pub fn main(client_name: &str, real: fn() -> Result<Backends, String>) -> i32 {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let a = match parse_args(&args) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("{e}");
            return 2;
        }
    };
    let backends = if a.fake {
        fakes::backends(a.private.as_ref().map(|_| FAKE_TARGET)).0
    } else {
        match real() {
            Ok(b) => b,
            Err(e) => {
                eprintln!("{e}");
                return 2;
            }
        }
    };
    exit_code(run_with_output(client_name, &a, backends, RunHooks::fake(), |line| {
        println!("{line}")
    }))
}

/// What an OS binary adds to [`run`]: the real Private-mode target, the
/// user-input monitor (low-level hooks on Windows), and the voice.
pub struct RunHooks {
    /// The app instance `--private NAME` binds to.
    pub target: TargetBinding,
    /// User input from the OS monitor. The session owns it and polls it
    /// between brain messages and before every command (Esc twice stops
    /// everything, other input takes over).
    pub user_events: UserMonitor,
    /// Push to talk (`--voice`); None in a client without it.
    pub voice: Option<VoiceHooks>,
    /// Spoken replies (`--speak`); None in a client without a voice.
    pub speaker: Option<Box<dyn Speaker>>,
}

/// The talk keys and the microphone of a `--voice` run.
pub struct VoiceHooks {
    /// Talk changes since the last call (hold Ctrl+Space).
    pub talk: Box<dyn FnMut() -> Vec<Talk>>,
    pub mic: Box<dyn Microphone>,
}

impl RunHooks {
    /// The hooks of a `--fake` run: the fake target, no user input, no voice.
    pub fn fake() -> Self {
        RunHooks {
            target: FAKE_TARGET,
            user_events: Box::new(Vec::new),
            voice: None,
            speaker: None,
        }
    }
}

/// Said once when a voice run starts.
pub const TALK_HINT: &str = "Hold Ctrl+Space and talk; let go to send. Ctrl+Space also reaches the app in front. \
                             Esc twice stops everything.";

/// Private mode for the bound instance `target` of the app `name`: the
/// display is chosen once (on Windows, the one showing most of its top
/// window); capture still checks the bound instance on every frame.
pub fn private_scope(
    platform: Option<&str>,
    backends: &Backends,
    target: TargetBinding,
    name: &str,
) -> Result<CaptureScope, String> {
    let display = if platform == Some("windows") {
        match backends.capture.displays().as_slice() {
            [] => return Err("no display".into()),
            [only] => only.id,
            displays => private_display(target, displays, &backends.capture.windows())
                .ok_or_else(|| format!("no visible window of {name:?} on any display"))?,
        }
    } else {
        1
    };
    Ok(CaptureScope::Private {
        display,
        binding: target,
        name: name.to_string(),
    })
}

/// Connect, send one request, answer the brain until the task ends or time is up.
/// A timeout or a task the brain stopped is an error; its lines are dropped
/// (the binaries use [`run_with_output`], which prints them first).
pub fn run(client_name: &str, a: &Args, backends: Backends) -> Result<Vec<String>, String> {
    run_with(client_name, a, backends, RunHooks::fake())
}

/// [`run`] with a real target and a user-input monitor.
pub fn run_with(client_name: &str, a: &Args, backends: Backends, hooks: RunHooks) -> Result<Vec<String>, String> {
    let mut lines = Vec::new();
    run_with_output(client_name, a, backends, hooks, |line| lines.push(line))?;
    Ok(lines)
}

/// [`run_with`] that hands each line to `output` as it comes, so command
/// results and replies stay visible even when the task fails.
pub fn run_with_output(
    client_name: &str,
    a: &Args,
    backends: Backends,
    hooks: RunHooks,
    mut output: impl FnMut(String),
) -> Result<(), String> {
    // Don't submit a task the client would abandon at once.
    if a.text.is_some() && a.seconds == 0 {
        return Err(TASK_TIMEOUT.into());
    }
    if a.mode == Mode::Drive && !a.drive_consent {
        return Err("drive mode needs your consent first".into());
    }
    let RunHooks {
        target,
        user_events,
        voice,
        mut speaker,
    } = hooks;
    let mut voice = match (a.voice, voice) {
        (true, None) => return Err("--voice needs a microphone and talk keys, which this client does not have".into()),
        (true, voice) => voice,
        (false, _) => None,
    };
    if !a.speak {
        speaker = None;
    } else if speaker.is_none() {
        return Err("--speak needs a system voice, which this client does not have".into());
    }
    let mut cfg = ClientConfig::new(client_name);
    cfg.mode = a.mode;
    cfg.drive_consent = a.mode == Mode::Drive && a.drive_consent;
    if let Some(name) = &a.private {
        cfg.scope = private_scope(cfg.platform.as_deref(), &backends, target, name)?;
    }
    let t = WsTransport::connect(&a.brain, Duration::from_secs(5))?;
    let mut c = Client::new(cfg, t, backends);
    c.set_user_monitor(user_events);
    let created = c.start(Duration::from_secs(5)).map_err(|e| match a.mode {
        // The brain closes a drive session it will not allow at once.
        Mode::Drive => format!("{e}: {DRIVE_REFUSED_HINT}"),
        _ => e,
    })?;
    output(format!("session {} with {}", created.session, created.brain));
    c.capture_once()?;
    let mut shown = Shown::default();
    let start = Instant::now();
    let budget = Duration::from_secs(a.seconds);
    let outcome = match (&a.text, voice.as_mut()) {
        (Some(text), _) => {
            c.send_text(text)?;
            wait_for_task(&mut c, budget, || start.elapsed(), &mut speaker)
        }
        (None, Some(voice)) => {
            let mut talking = false;
            let outcome = voice_loop(
                &mut c,
                voice,
                &mut speaker,
                &mut talking,
                budget,
                || start.elapsed(),
                &mut output,
                &mut shown,
            );
            if talking {
                // Never leave the microphone on; nothing more is sent.
                let _ = voice.mic.stop();
            }
            outcome
        }
        (None, None) => Ok(()), // a connection check
    };
    if let Some(s) = speaker.as_mut() {
        if c.stopped() {
            s.stop();
        } else {
            s.finish(); // let the last reply be heard before the run ends
        }
    }
    // Exit: let go of anything the agent still holds (the Drop does it too,
    // for error paths; this one reports what was released).
    let released = c.release_input();
    show_new(&c, &mut shown, &mut output);
    if c.stopped() {
        output("stopped: Esc pressed twice".into());
    }
    if !released.is_empty() {
        output(format!("released: {}", released.join(", ")));
    }
    outcome
}

/// How many results, replies and errors are already printed.
#[derive(Default)]
struct Shown {
    results: usize,
    said: usize,
    errors: usize,
}

/// Print what came since the last call: command results, `say` lines and
/// brain errors. A refusal is the run's own error (stderr), not a line.
fn show_new<T: Transport>(c: &Client<T>, shown: &mut Shown, output: &mut impl FnMut(String)) {
    for r in &c.results[shown.results..] {
        output(result_row(r, c.command_lines.get(&r.cmd_id)));
    }
    shown.results = c.results.len();
    for s in &c.said[shown.said..] {
        output(format!("say: {s}"));
    }
    shown.said = c.said.len();
    for e in c.errors[shown.errors..]
        .iter()
        .filter(|e| !REFUSED.contains(&e.code.as_str()))
    {
        output(format!("brain error {}: {}", e.code, e.message));
    }
    shown.errors = c.errors.len();
}

/// Speak the `say` lines that came since the last call.
fn speak_new<T: Transport>(c: &Client<T>, speaker: &mut Option<Box<dyn Speaker>>, spoken: &mut usize) {
    if let Some(s) = speaker.as_mut() {
        for line in &c.said[*spoken..] {
            s.speak(line);
        }
    }
    *spoken = c.said.len();
}

/// The send of one push to talk: the rest of the audio, then the end.
pub(crate) fn send_utterance<T: Transport>(c: &mut Client<T>, voice: &mut VoiceHooks) -> Result<(), String> {
    let rest = voice.mic.stop()?;
    c.send_audio(&rest)?;
    c.end_audio()
}

/// `--voice`: request after request, each said with Ctrl+Space held, until
/// Esc twice or `budget`. Lines are printed as they come. A request the brain
/// refuses (no key, dry-run only) ends the run, as with `--text`. `talking`
/// says whether the microphone is still recording when it returns.
#[allow(clippy::too_many_arguments)]
fn voice_loop<T: Transport>(
    c: &mut Client<T>,
    voice: &mut VoiceHooks,
    speaker: &mut Option<Box<dyn Speaker>>,
    talking: &mut bool,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    output: &mut impl FnMut(String),
    shown: &mut Shown,
) -> Result<(), String> {
    output(TALK_HINT.into());
    let mut spoken = c.said.len();
    let mut since = Duration::ZERO;
    let mut last_frame = elapsed();
    loop {
        let now = elapsed();
        if now >= budget {
            return Ok(());
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        for t in (voice.talk)() {
            match t {
                Talk::Start if !*talking => {
                    if let Some(s) = speaker.as_mut() {
                        s.stop(); // talking silences the reply
                    }
                    voice.mic.start()?;
                    *talking = true;
                    since = now;
                    output("listening".into());
                }
                Talk::End if *talking => {
                    *talking = false;
                    send_utterance(c, voice)?;
                    output("sent".into());
                }
                _ => {}
            }
        }
        if *talking {
            let pcm = voice.mic.take()?;
            c.send_audio(&pcm)?;
            if now.saturating_sub(since) > Duration::from_secs(MAX_TALK_S + 1) {
                // The brain says it was too long; the microphone goes off now.
                *talking = false;
                send_utterance(c, voice)?;
            }
        }
        let wait = Duration::from_millis(if *talking { 20 } else { 100 });
        let event = c.pump(budget.saturating_sub(elapsed()).min(wait))?;
        show_new(c, shown, output);
        speak_new(c, speaker, &mut spoken);
        match event {
            Some(BrainEvent::Error(e)) if REFUSED.contains(&e.code.as_str()) => {
                return Err(format!("the brain refused the request ({}): {}", e.code, e.message));
            }
            Some(BrainEvent::TaskUpdated(t)) if matches!(t.state.as_str(), "done" | "stopped") => {
                output(format!("task {}: {}", t.state, t.title));
            }
            _ => {}
        }
        if c.stopped() {
            return Ok(());
        }
        if elapsed().saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
}

/// Brain error codes that mean the request never became a task (no API key
/// for the model, a brain that only plans): waiting for it to finish would
/// only run out the clock, so the run ends at once with the brain's words.
pub(crate) const REFUSED: &[&str] = &["missing_key", "dry_run_only"];

/// One command's line of output: its id, whether it ran, the line the brain
/// sent, what dry-run planned for it, and why it failed.
fn result_row(r: &crate::protocol::CommandResult, line: Option<&String>) -> String {
    let mut row = format!("{} ok={}", r.cmd_id, r.ok);
    if let Some(line) = line {
        row.push(' ');
        row.push_str(line);
    }
    let planned = r
        .observed
        .as_ref()
        .and_then(|o| o.get("planned"))
        .and_then(|p| p.as_array())
        .map(|p| p.iter().filter_map(|e| e.as_str()).collect::<Vec<_>>().join("; "));
    if let Some(planned) = planned.filter(|p| !p.is_empty()) {
        row.push_str(" -> ");
        row.push_str(&planned);
    }
    if let Some(error) = &r.error {
        row.push_str(" error: ");
        row.push_str(error);
    }
    row
}

/// Answer the brain until the task ends. `Ok` when it is done or the user
/// pressed Esc twice (their own stop, reported as a line); an error when the
/// brain refused the request, stopped the task (with its reason when the
/// brain gave one) or `budget` ran out. Polls take the remaining budget, so a
/// huge `--seconds` never overflows an `Instant`.
fn wait_for_task<T: Transport>(
    c: &mut Client<T>,
    budget: Duration,
    mut elapsed: impl FnMut() -> Duration,
    speaker: &mut Option<Box<dyn Speaker>>,
) -> Result<(), String> {
    let mut last_frame = Duration::ZERO;
    // Only errors that came after the request explain how it ended.
    let earlier = c.errors.len();
    let mut spoken = c.said.len();
    loop {
        let remaining = budget.saturating_sub(elapsed());
        if remaining.is_zero() {
            break;
        }
        c.poll_user()?;
        if c.stopped() {
            return Ok(());
        }
        let event = c.pump(remaining.min(Duration::from_millis(100)))?;
        speak_new(c, speaker, &mut spoken);
        if c.stopped() {
            return Ok(()); // Esc twice while a batch ran
        }
        match event {
            Some(BrainEvent::Error(e)) if REFUSED.contains(&e.code.as_str()) => {
                return Err(format!("the brain refused the request ({}): {}", e.code, e.message));
            }
            Some(BrainEvent::TaskUpdated(t)) => match t.state.as_str() {
                "done" => return Ok(()),
                "stopped" => {
                    return Err(match c.errors[earlier..].last() {
                        Some(e) => format!("task stopped ({}): {}", e.code, e.message),
                        None => "task stopped".into(),
                    });
                }
                _ => {}
            },
            _ => {}
        }
        // A read can cross both the refresh interval and the task timeout.
        let now = elapsed();
        if now >= budget {
            break;
        }
        if now.saturating_sub(last_frame) >= Duration::from_secs(1) {
            c.capture_once()?;
            last_frame = elapsed();
        }
    }
    Err(TASK_TIMEOUT.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(v: &[&str]) -> Vec<String> {
        v.iter().map(|x| x.to_string()).collect()
    }

    #[test]
    fn refresh_only_while_the_task_is_pending() {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let check = |states: &[&str], seconds, expected, frames| {
            let (transport, mut brain) = mem_pair();
            let (backends, h) = fakes::backends(Some(FAKE_TARGET));
            let mut cfg = ClientConfig::new("test");
            cfg.scope = CaptureScope::Private {
                display: 1,
                binding: FAKE_TARGET,
                name: "Fixture".into(),
            };
            let mut c = Client::new(cfg, transport, backends);
            let created = json!({"session": "s_1", "brain": "test"});
            brain
                .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
                .unwrap();
            c.start(Duration::from_secs(1)).unwrap();
            c.capture_once().unwrap();
            for (i, state) in states.iter().enumerate() {
                let task = json!({"task_id": 1, "state": state, "title": "test"});
                brain
                    .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, i as u64 + 2, &task))
                    .unwrap();
            }
            // The first read reaches the one-second refresh boundary.
            let budget = Duration::from_secs(seconds);
            let mut clock = [0, 1, 1, 1].into_iter().map(Duration::from_secs);
            let outcome = wait_for_task(&mut c, budget, || clock.next().unwrap_or(budget), &mut None);
            assert_eq!(outcome, expected);
            assert_eq!(*h.grabs.borrow(), frames);
            assert_eq!(h.ax_reads.borrow().len(), frames as usize);
        };
        check(&["done"], u64::MAX, Ok(()), 1);
        check(&["stopped"], 2, Err("task stopped".into()), 1);
        check(&["active"], 1, Err(TASK_TIMEOUT.into()), 1);
        check(&["active", "done"], 2, Ok(()), 2);
    }

    /// A started client and its brain end, for `wait_for_task` tests.
    fn started() -> (Client<crate::transport::MemTransport>, crate::transport::MemTransport) {
        use crate::protocol::{encode, ev};
        use crate::transport::mem_pair;
        use serde_json::json;

        let (transport, mut brain) = mem_pair();
        let mut c = Client::new(ClientConfig::new("test"), transport, fakes::backends(None).0);
        let created = json!({"session": "s_1", "brain": "test"});
        brain
            .send_text(encode(ev::SESSION_CREATED, Some("s_1"), 0.0, 1, &created))
            .unwrap();
        c.start(Duration::from_secs(1)).unwrap();
        (c, brain)
    }

    fn brain_error(brain: &mut crate::transport::MemTransport, id: u64, code: &str, message: &str) {
        use crate::protocol::{encode, ev};
        let data = serde_json::json!({"code": code, "message": message});
        brain.send_text(encode(ev::ERROR, Some("s_1"), 1.0, id, &data)).unwrap();
    }

    fn task_state(brain: &mut crate::transport::MemTransport, id: u64, state: &str) {
        use crate::protocol::{encode, ev};
        let task = serde_json::json!({"task_id": 1, "state": state, "title": "test"});
        brain
            .send_text(encode(ev::TASK_UPDATED, Some("s_1"), 1.0, id, &task))
            .unwrap();
    }

    #[test]
    fn a_refused_request_ends_at_once_with_the_brains_words() {
        for code in REFUSED {
            let (mut c, mut brain) = started();
            brain_error(
                &mut brain,
                2,
                code,
                "No key for Anthropic. Add it in Settings > Models, or set ANTHROPIC_API_KEY.",
            );
            // A budget the test would never wait out: the refusal ends it.
            let outcome = wait_for_task(&mut c, Duration::from_secs(3600), || Duration::ZERO, &mut None);
            assert_eq!(
                outcome,
                Err(format!(
                    "the brain refused the request ({code}): No key for Anthropic. Add it in Settings > Models, or set ANTHROPIC_API_KEY."
                ))
            );
        }
    }

    #[test]
    fn a_stopped_task_says_why_with_the_latest_error_since_the_request() {
        let (mut c, mut brain) = started();
        brain_error(&mut brain, 2, "audio", "No speech heard"); // before the request: not the reason
        c.pump(Duration::from_millis(100)).unwrap();
        task_state(&mut brain, 3, "stopped");
        assert_eq!(
            wait_for_task(&mut c, Duration::from_secs(3600), || Duration::ZERO, &mut None),
            Err("task stopped".into())
        );

        let (mut c, mut brain) = started();
        brain_error(&mut brain, 2, "instant", "a first problem");
        brain_error(&mut brain, 3, "timeout", "Task exceeded its time limit");
        task_state(&mut brain, 4, "stopped");
        assert_eq!(
            wait_for_task(&mut c, Duration::from_secs(3600), || Duration::ZERO, &mut None),
            Err("task stopped (timeout): Task exceeded its time limit".into())
        );
        // A non-refusal error does not end the wait by itself.
        let (mut c, mut brain) = started();
        brain_error(&mut brain, 2, "audio_busy", "Still transcribing, try again");
        task_state(&mut brain, 3, "done");
        assert_eq!(
            wait_for_task(&mut c, Duration::from_secs(3600), || Duration::ZERO, &mut None),
            Ok(())
        );
    }

    #[test]
    fn result_rows_show_the_line_the_plan_and_the_error() {
        use crate::protocol::CommandResult;
        use serde_json::json;

        let planned = CommandResult {
            cmd_id: "c1".into(),
            ok: true,
            at: 1.0,
            error: None,
            observed: Some(json!({"via": "dry-run", "planned": ["mouse_move 10,20", "mouse_down left"]})),
        };
        assert_eq!(
            result_row(&planned, Some(&"click 10,20".to_string())),
            "c1 ok=true click 10,20 -> mouse_move 10,20; mouse_down left"
        );
        let failed = CommandResult {
            cmd_id: "c2".into(),
            ok: false,
            at: 1.0,
            error: Some("no_frame_mapping".into()),
            observed: None,
        };
        assert_eq!(
            result_row(&failed, Some(&"type hello".to_string())),
            "c2 ok=false type hello error: no_frame_mapping"
        );
        let noop = CommandResult {
            cmd_id: "c3".into(),
            ok: true,
            at: 1.0,
            error: None,
            observed: Some(json!({"via": "noop"})),
        };
        assert_eq!(result_row(&noop, None), "c3 ok=true");
    }

    #[test]
    fn drive_is_parsed_only_for_a_client_that_asks_and_never_allowed_by_a_flag() {
        let a = parse_args_with_drive(&s(&["--fake", "--mode", "drive"])).unwrap();
        assert_eq!((a.mode, a.drive_consent), (Mode::Drive, false));
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args_with_drive(&s(&["--mode", "drive", "--drive-consent"])).is_err());
        // Parsed is not allowed: the run refuses before it connects anywhere.
        let refused = run("test", &a, fakes::backends(None).0).unwrap_err();
        assert_eq!(refused, "drive mode needs your consent first");
    }

    #[test]
    fn drive_consent_is_typed_in_a_terminal_after_the_notice() {
        let ask = |terminal: bool, typed: &str| {
            let mut out = Vec::new();
            let result = ask_drive_consent(terminal, &mut typed.as_bytes(), &mut out);
            (result, String::from_utf8(out).unwrap())
        };
        let (allowed, shown) = ask(true, "drive\n");
        assert_eq!(allowed, Ok(()));
        assert!(shown.starts_with(DRIVE_NOTICE), "{shown}");
        assert!(shown.contains("Esc twice") && shown.ends_with("Type drive to allow it for this run: "));
        assert_eq!(ask(true, "  DRIVE \r\n").0, Ok(()));
        for no in ["", "\n", "y\n", "yes\n", "drive mode\n", "driv\n"] {
            assert_eq!(
                ask(true, no).0,
                Err("drive mode not allowed: nothing runs".into()),
                "{no:?}"
            );
        }
        // A pipe or a script cannot answer for the user, even with the word.
        let (piped, shown) = ask(false, "drive\n");
        assert!(piped.unwrap_err().contains("cannot be allowed from a script or a pipe"));
        assert!(shown.is_empty(), "nothing asked: {shown}");
    }

    #[test]
    fn voice_runs_until_esc_twice_and_needs_a_microphone() {
        let a = parse_args(&s(&["--fake", "--voice"])).unwrap();
        assert!(a.voice && !a.speak);
        assert_eq!(a.seconds, u64::MAX, "until Esc twice");
        let a = parse_args(&s(&["--voice", "--seconds", "60", "--speak"])).unwrap();
        assert_eq!((a.seconds, a.speak), (60, true));
        assert!(parse_args(&s(&["--voice", "--text", "hi"])).is_err());
        // A client without a microphone or a voice refuses before it connects.
        let refused = run(
            "test",
            &parse_args(&s(&["--fake", "--voice"])).unwrap(),
            fakes::backends(None).0,
        );
        assert!(refused.unwrap_err().contains("needs a microphone"));
        let refused = run(
            "test",
            &parse_args(&s(&["--fake", "--speak"])).unwrap(),
            fakes::backends(None).0,
        );
        assert!(refused.unwrap_err().contains("needs a system voice"));
    }

    #[test]
    fn dry_run_is_the_default_and_drive_is_refused() {
        let a = parse_args(&s(&["--fake", "--text", "hi"])).unwrap();
        assert_eq!(
            (a.mode, a.fake, a.brain.as_str()),
            (Mode::DryRun, true, DEFAULT_BRAIN_URL)
        );
        assert!(parse_args(&s(&["--text", "  "])).is_err());
        assert!(parse_args(&s(&["--mode", "drive"])).is_err());
        assert!(parse_args(&s(&["--mode"])).is_err());
        assert!(parse_args(&s(&["--bogus"])).is_err());
        assert_eq!(
            parse_args(&s(&["--mode", "background", "--private", "FixtureApp"]))
                .unwrap()
                .private
                .as_deref(),
            Some("FixtureApp")
        );
    }
}
