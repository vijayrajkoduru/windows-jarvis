//! The real microphone and system voice. These record from the default
//! microphone for under a second and say one short line aloud, so they run
//! only when FREEFALL_WINDOWS_AUDIO=1 on a computer whose owner agreed.
//! Elsewhere they return at once.
#![cfg(windows)]

use std::time::{Duration, Instant};

use freefall_client_core::voice::{Microphone, RATE, Speaker};
use freefall_windows::win;

fn enabled() -> bool {
    if std::env::var("FREEFALL_WINDOWS_AUDIO").as_deref() != Ok("1") {
        eprintln!("skipped: set FREEFALL_WINDOWS_AUDIO=1 to record from the microphone and speak aloud");
        return false;
    }
    true
}

#[test]
fn the_default_microphone_records_24khz_mono_only_while_started() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let mut mic = win::mic::WinMic::open().unwrap();
    assert!(mic.take().unwrap().is_empty(), "nothing before start");
    let started = Instant::now();
    mic.start().unwrap();
    std::thread::sleep(Duration::from_millis(400));
    let mut got = mic.take().unwrap();
    std::thread::sleep(Duration::from_millis(300));
    got.extend(mic.stop().unwrap());
    let seconds = started.elapsed().as_secs_f64();
    let expected = seconds * RATE as f64;
    // Device periods (10 ms) and start-up latency: within a fifth.
    assert!(
        (got.len() as f64 - expected).abs() < expected * 0.2,
        "{} samples in {seconds:.2} s, expected about {expected:.0}",
        got.len()
    );
    std::thread::sleep(Duration::from_millis(200));
    assert!(mic.take().unwrap().is_empty(), "stopped means not recording");
    assert!(mic.stop().unwrap().is_empty());
    // Again, as on the next Ctrl+Space: nothing from the pause is sent.
    mic.start().unwrap();
    std::thread::sleep(Duration::from_millis(200));
    let again = mic.stop().unwrap();
    assert!(
        again.len() < (0.2 * 1.3 * RATE as f64) as usize,
        "{} samples after a 0.2 s talk",
        again.len()
    );
}

#[test]
fn the_system_voice_speaks_and_is_silenced_at_once() {
    if !enabled() {
        return;
    }
    win::init().unwrap();
    let mut voice = win::speech::WinSpeech::open().unwrap();
    voice.speak("Freefall voice test. This line is cut off part way through, on purpose, to check stopping.");
    std::thread::sleep(Duration::from_millis(600));
    let t = Instant::now();
    voice.stop();
    voice.finish();
    assert!(t.elapsed() < Duration::from_millis(500), "stopped in {:?}", t.elapsed());
    // Markup is read as text, never followed.
    let t = Instant::now();
    voice.speak("<silence msec=\"30000\"/>");
    voice.finish();
    assert!(
        t.elapsed() < Duration::from_secs(10),
        "markup was obeyed: {:?}",
        t.elapsed()
    );
}
