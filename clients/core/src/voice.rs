//! Push to talk and spoken replies, OS-neutral.
//!
//! Hold Ctrl+Space to talk, as on macOS. The microphone records only while
//! both are held, and what it hears goes to the brain as it comes (media kind
//! 2: PCM16, 24 kHz, mono), so the brain can start transcribing before the
//! keys are let go of; letting go of either key sends `input.audio.end`.
//! The client never swallows keys, so Ctrl+Space also reaches the app in
//! front, as any shortcut does.
//!
//! Spoken replies are off unless the user asks for them: `say` lines are then
//! read aloud by the system's own voice, and talking or Esc twice silences it.

/// What the brain takes: PCM16, 24 kHz, mono.
pub const RATE: u32 = 24_000;
/// The longest push to talk the brain transcribes. The client lets go of
/// the microphone a second later, so the brain can say it was too long.
pub const MAX_TALK_S: u64 = 120;
/// Audio is sent in frames of at most 100 ms.
pub const FRAME_SAMPLES: usize = (RATE / 10) as usize;

/// A key as the talk detector sees it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TalkKey {
    LeftCtrl,
    RightCtrl,
    Space,
    Other,
}

/// A change in talking.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Talk {
    Start,
    End,
}

/// Hold Ctrl+Space to talk. Talking starts when Space goes down while
/// either Ctrl is held, and ends when Space or the last Ctrl is let go of.
/// Key repeat while held changes nothing. Feed it the user's keys only: the
/// agent's own tagged input never starts or ends talking.
#[derive(Debug, Default)]
pub struct TalkKeys {
    left_ctrl: bool,
    right_ctrl: bool,
    space: bool,
    talking: bool,
}

impl TalkKeys {
    pub fn talking(&self) -> bool {
        self.talking
    }

    pub fn key(&mut self, key: TalkKey, down: bool) -> Option<Talk> {
        match key {
            TalkKey::LeftCtrl => self.left_ctrl = down,
            TalkKey::RightCtrl => self.right_ctrl = down,
            TalkKey::Space => {
                let pressed = down && !self.space;
                self.space = down;
                if pressed && self.ctrl() && !self.talking {
                    self.talking = true;
                    return Some(Talk::Start);
                }
            }
            TalkKey::Other => return None,
        }
        self.end_unless_held()
    }

    /// What the keyboard says is held right now (`GetAsyncKeyState`): a
    /// key-up the hooks missed (an elevated window had focus) still ends
    /// talking, so the microphone is never left on.
    pub fn physical(&mut self, ctrl: bool, space: bool) -> Option<Talk> {
        if !ctrl {
            self.left_ctrl = false;
            self.right_ctrl = false;
        }
        if !space {
            self.space = false;
        }
        self.end_unless_held()
    }

    /// End talking now (too long, the session stopped).
    pub fn end(&mut self) -> Option<Talk> {
        std::mem::take(&mut self.talking).then_some(Talk::End)
    }

    fn ctrl(&self) -> bool {
        self.left_ctrl || self.right_ctrl
    }

    fn end_unless_held(&mut self) -> Option<Talk> {
        if self.talking && !(self.space && self.ctrl()) {
            return self.end();
        }
        None
    }
}

/// Microphone samples to what the brain takes, across calls: mix the
/// channels down, low-pass when the device rate is higher, resample
/// linearly to 24 kHz, round to PCM16. Good enough for speech recognition.
#[derive(Debug, Clone)]
pub struct Converter {
    channels: usize,
    from: u32,
    /// Where the next output sample falls, in input samples from the
    /// start of the next chunk (-1 is the last sample of the previous one).
    pos: f64,
    last: f32,
    /// The previous mono sample, for the low-pass.
    prev: f32,
    primed: bool,
}

impl Converter {
    pub fn new(rate: u32, channels: u16) -> Result<Converter, String> {
        if rate == 0 || channels == 0 {
            return Err(format!("microphone: unusable format ({rate} Hz, {channels} channels)"));
        }
        Ok(Converter {
            channels: channels as usize,
            from: rate,
            pos: 0.0,
            last: 0.0,
            prev: 0.0,
            primed: false,
        })
    }

    /// Forget the previous recording: the next chunk starts a new one.
    pub fn reset(&mut self) {
        self.primed = false;
        self.pos = 0.0;
    }

    /// Interleaved float samples (-1..1).
    pub fn push_f32(&mut self, interleaved: &[f32], out: &mut Vec<i16>) {
        let mono: Vec<f32> = interleaved
            .chunks_exact(self.channels)
            .map(|frame| frame.iter().sum::<f32>() / self.channels as f32)
            .collect();
        self.push_mono(&mono, out);
    }

    /// Interleaved PCM16 samples.
    pub fn push_i16(&mut self, interleaved: &[i16], out: &mut Vec<i16>) {
        let mono: Vec<f32> = interleaved
            .chunks_exact(self.channels)
            .map(|frame| frame.iter().map(|s| *s as f32 / 32768.0).sum::<f32>() / self.channels as f32)
            .collect();
        self.push_mono(&mono, out);
    }

    fn push_mono(&mut self, input: &[f32], out: &mut Vec<i16>) {
        if input.is_empty() {
            return;
        }
        let mut x: Vec<f32> = input.to_vec();
        if !self.primed {
            self.prev = x[0];
        }
        if self.from > RATE {
            // Two-tap average: halves what would fold back below 12 kHz.
            for s in x.iter_mut() {
                let here = *s;
                *s = (here + self.prev) / 2.0;
                self.prev = here;
            }
        }
        if !self.primed {
            self.last = x[0];
            self.pos = 0.0;
            self.primed = true;
        }
        let step = self.from as f64 / RATE as f64;
        let n = x.len();
        let at = |i: isize, last: f32| if i < 0 { last } else { x[i as usize] };
        while self.pos <= (n - 1) as f64 {
            let i = self.pos.floor() as isize;
            let frac = (self.pos - i as f64) as f32;
            let a = at(i, self.last);
            let b = if i < n as isize - 1 { x[(i + 1) as usize] } else { a };
            out.push(to_i16(a + (b - a) * frac));
            self.pos += step;
        }
        self.pos -= n as f64;
        self.last = x[n - 1];
    }
}

/// The inverse of `push_i16`'s scale (1/32768), so PCM16 passes through exactly.
fn to_i16(s: f32) -> i16 {
    (s * 32768.0).round().clamp(-32768.0, 32767.0) as i16
}

/// The microphone, opened when a voice run starts (so a missing or blocked
/// microphone is said at once) and recording only while the talk keys are
/// held.
pub trait Microphone {
    /// Start recording. Nothing from before is kept.
    fn start(&mut self) -> Result<(), String>;
    /// PCM16, 24 kHz, mono, recorded since the last call.
    fn take(&mut self) -> Result<Vec<i16>, String>;
    /// Stop recording; what was recorded since the last `take`.
    fn stop(&mut self) -> Result<Vec<i16>, String>;
}

/// Spoken replies.
pub trait Speaker {
    /// Queue one line; lines play in order.
    fn speak(&mut self, text: &str);
    /// Stop now and drop everything queued.
    fn stop(&mut self);
    /// Let what is queued play out (bounded), before the run ends.
    fn finish(&mut self) {}
}

/// PCM16 samples as the little-endian bytes the brain reads.
pub fn pcm_bytes(samples: &[i16]) -> Vec<u8> {
    samples.iter().flat_map(|s| s.to_le_bytes()).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    use TalkKey::*;

    #[test]
    fn ctrl_then_space_talks_until_either_is_let_go_of() {
        let mut k = TalkKeys::default();
        assert_eq!(k.key(LeftCtrl, true), None);
        assert_eq!(k.key(Space, true), Some(Talk::Start));
        // Key repeat while held: nothing.
        assert_eq!(k.key(Space, true), None);
        assert_eq!(k.key(LeftCtrl, true), None);
        assert_eq!(k.key(Other, true), None, "other keys do not end it");
        assert_eq!(k.key(Space, false), Some(Talk::End));
        assert_eq!(k.key(LeftCtrl, false), None);

        // Let go of Ctrl first; either Ctrl works; holding both, one is not enough to end.
        assert_eq!(k.key(RightCtrl, true), None);
        assert_eq!(k.key(LeftCtrl, true), None);
        assert_eq!(k.key(Space, true), Some(Talk::Start));
        assert_eq!(k.key(RightCtrl, false), None);
        assert_eq!(k.key(LeftCtrl, false), Some(Talk::End));
        assert_eq!(k.key(Space, false), None);
    }

    #[test]
    fn space_alone_or_space_first_never_talks() {
        let mut k = TalkKeys::default();
        assert_eq!(k.key(Space, true), None);
        assert_eq!(k.key(Space, false), None);
        // Space held, then Ctrl: not the chord (Space was already down).
        assert_eq!(k.key(Space, true), None);
        assert_eq!(k.key(LeftCtrl, true), None);
        assert_eq!(k.key(Space, true), None, "a repeat is not a new press");
        assert!(!k.talking());
        // A fresh Space press while Ctrl is held is.
        assert_eq!(k.key(Space, false), None);
        assert_eq!(k.key(Space, true), Some(Talk::Start));
    }

    #[test]
    fn a_missed_key_up_still_ends_talking() {
        let mut k = TalkKeys::default();
        k.key(LeftCtrl, true);
        assert_eq!(k.key(Space, true), Some(Talk::Start));
        assert_eq!(k.physical(true, true), None);
        // The hooks never saw Space go up: the keyboard says it is up.
        assert_eq!(k.physical(true, false), Some(Talk::End));
        assert_eq!(k.physical(true, false), None);
        // And the stale state does not start talking on the next Space.
        k.key(LeftCtrl, true);
        assert_eq!(k.key(Space, true), Some(Talk::Start));
        assert_eq!(k.end(), Some(Talk::End));
        assert_eq!(k.end(), None);
    }

    #[test]
    fn the_converter_mixes_down_and_resamples_to_24_khz() {
        // 48 kHz stereo, one second of a constant: 24,000 mono samples.
        let mut c = Converter::new(48_000, 2).unwrap();
        let mut out = Vec::new();
        let chunk = vec![0.5f32; 480 * 2]; // 10 ms
        for _ in 0..100 {
            c.push_f32(&chunk, &mut out);
        }
        assert!((23_990..=24_010).contains(&out.len()), "{}", out.len());
        assert!(out.iter().all(|s| (*s - 16384).abs() <= 1), "{:?}", &out[..4]);

        // Left and right are averaged.
        let mut c = Converter::new(24_000, 2).unwrap();
        let mut out = Vec::new();
        c.push_f32(&[1.0, 0.0, 1.0, 0.0], &mut out);
        assert_eq!(out, [16384, 16384]);

        // 24 kHz mono PCM16 passes through unchanged, across chunks.
        let mut c = Converter::new(24_000, 1).unwrap();
        let mut out = Vec::new();
        c.push_i16(&[0, 1000, -1000], &mut out);
        c.push_i16(&[32767, -32768], &mut out);
        assert_eq!(out, [0, 1000, -1000, 32767, -32768]);
    }

    #[test]
    fn resampling_keeps_a_tone_and_its_length_at_odd_rates() {
        // 1 kHz at 44.1 kHz in 7 ms chunks: the output is a 1 kHz tone at 24 kHz.
        let rate = 44_100;
        let tone: Vec<f32> = (0..rate)
            .map(|i| (2.0 * std::f32::consts::PI * 1000.0 * i as f32 / rate as f32).sin() * 0.5)
            .collect();
        let mut c = Converter::new(rate, 1).unwrap();
        let mut out = Vec::new();
        for chunk in tone.chunks(309) {
            c.push_f32(chunk, &mut out);
        }
        assert!((23_990..=24_010).contains(&out.len()), "{}", out.len());
        // Count rising zero crossings: about 1,000 in one second.
        let crossings = out.windows(2).filter(|w| w[0] < 0 && w[1] >= 0).count();
        assert!((995..=1005).contains(&crossings), "{crossings}");
        // The two-tap low-pass costs little at 1 kHz.
        let peak = out.iter().map(|s| s.unsigned_abs()).max().unwrap();
        assert!((15_500..=16_400).contains(&peak), "{peak}");
    }

    #[test]
    fn a_reset_starts_a_new_recording_and_bad_formats_are_refused() {
        let mut c = Converter::new(48_000, 1).unwrap();
        let mut out = Vec::new();
        c.push_f32(&[1.0; 10], &mut out);
        c.reset();
        out.clear();
        c.push_f32(&[-1.0; 10], &mut out);
        assert_eq!(out[0], -32768, "nothing of the old recording leaks in");
        assert!(Converter::new(0, 1).is_err());
        assert!(Converter::new(48_000, 0).is_err());
        assert_eq!(pcm_bytes(&[1, -2]), [1, 0, 0xfe, 0xff]);
    }
}
