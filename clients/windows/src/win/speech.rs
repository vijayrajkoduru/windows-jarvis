//! Spoken replies: the system voice through SAPI (Settings > Time & language >
//! Speech), on this computer, no key, no network. Lines queue and play in
//! order; talking or Esc twice silences it at once.

use freefall_client_core::voice::Speaker;
use windows::Win32::Media::Speech::{ISpVoice, SPF_ASYNC, SPF_IS_NOT_XML, SPF_PURGEBEFORESPEAK, SpVoice};
use windows::Win32::System::Com::{CLSCTX_ALL, CoCreateInstance};
use windows::core::{HSTRING, PCWSTR};

/// How long the end of a run waits for the last reply to be heard.
const FINISH_MS: u32 = 20_000;

pub struct WinSpeech {
    voice: ISpVoice,
}

impl WinSpeech {
    /// The default system voice. Call after win::init.
    pub fn open() -> Result<WinSpeech, String> {
        // SAFETY: a COM object created and used on this thread (MTA).
        let voice: ISpVoice = unsafe { CoCreateInstance(&SpVoice, None, CLSCTX_ALL) }
            .map_err(|e| format!("system voice: {e} (Settings > Time & language > Speech)"))?;
        Ok(WinSpeech { voice })
    }
}

impl Speaker for WinSpeech {
    fn speak(&mut self, text: &str) {
        let text = text.trim();
        if text.is_empty() {
            return;
        }
        // Plain text, never SAPI markup: a reply cannot change the voice or
        // play a file. Queued after anything still speaking.
        let wide = HSTRING::from(text);
        // SAFETY: the string outlives the call; SAPI copies it for async speech.
        let _ = unsafe { self.voice.Speak(&wide, (SPF_ASYNC.0 | SPF_IS_NOT_XML.0) as u32, None) };
    }

    fn stop(&mut self) {
        // SAFETY: an empty purge request stops the current line and drops the queue.
        let _ = unsafe {
            self.voice
                .Speak(PCWSTR::null(), (SPF_ASYNC.0 | SPF_PURGEBEFORESPEAK.0) as u32, None)
        };
    }

    fn finish(&mut self) {
        // SAFETY: waits on SAPI's own queue, bounded.
        let _ = unsafe { self.voice.WaitUntilDone(FINISH_MS) };
    }
}

impl Drop for WinSpeech {
    fn drop(&mut self) {
        self.stop();
    }
}
