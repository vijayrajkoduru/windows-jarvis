//! The microphone: the default recording device through WASAPI, shared mode.
//! Opened when a voice run starts (a missing or blocked microphone is said at
//! once), started only while the talk keys are held, so Windows shows its
//! microphone-in-use indicator only then. Samples go through the core's
//! [`Converter`] to PCM16, 24 kHz, mono.

use freefall_client_core::voice::{Converter, Microphone};
use windows::Win32::Media::Audio::{
    AUDCLNT_BUFFERFLAGS_SILENT, AUDCLNT_SHAREMODE_SHARED, IAudioCaptureClient, IAudioClient, IMMDeviceEnumerator,
    MMDeviceEnumerator, WAVEFORMATEX, WAVEFORMATEXTENSIBLE, eCapture, eConsole,
};
use windows::Win32::System::Com::{CLSCTX_ALL, CoCreateInstance, CoTaskMemFree};
use windows::core::GUID;

/// The device keeps up to a second of audio between reads.
const BUFFER_100NS: i64 = 10_000_000;
const WAVE_FORMAT_PCM: u16 = 1;
const WAVE_FORMAT_IEEE_FLOAT: u16 = 3;
const WAVE_FORMAT_EXTENSIBLE: u16 = 0xFFFE;
/// KSDATAFORMAT_SUBTYPE_IEEE_FLOAT and _PCM.
const SUBTYPE_FLOAT: GUID = GUID::from_u128(0x00000003_0000_0010_8000_00aa00389b71);
const SUBTYPE_PCM: GUID = GUID::from_u128(0x00000001_0000_0010_8000_00aa00389b71);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Sample {
    F32,
    I16,
}

/// The sample type of a mix format (shared mode is float32 in practice).
fn sample_type(tag: u16, bits: u16, sub: Option<GUID>) -> Result<Sample, String> {
    let float = match tag {
        WAVE_FORMAT_IEEE_FLOAT => true,
        WAVE_FORMAT_PCM => false,
        WAVE_FORMAT_EXTENSIBLE if sub == Some(SUBTYPE_FLOAT) => true,
        WAVE_FORMAT_EXTENSIBLE if sub == Some(SUBTYPE_PCM) => false,
        _ => return Err(format!("microphone: unsupported format (tag {tag:#x})")),
    };
    match (float, bits) {
        (true, 32) => Ok(Sample::F32),
        (false, 16) => Ok(Sample::I16),
        _ => Err(format!(
            "microphone: unsupported format ({bits}-bit {})",
            if float { "float" } else { "PCM" }
        )),
    }
}

pub struct WinMic {
    client: IAudioClient,
    capture: IAudioCaptureClient,
    sample: Sample,
    channels: usize,
    converter: Converter,
    running: bool,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| {
        // E_ACCESSDENIED: Settings > Privacy & security > Microphone.
        if e.code().0 as u32 == 0x8007_0005 {
            "microphone: Windows denied access. Turn on Settings > Privacy & security > Microphone > \
             \"Let desktop apps access your microphone\", then try again"
                .into()
        } else {
            format!("microphone: {what}: {e}")
        }
    }
}

impl WinMic {
    /// Open the default recording device (not started). Call after win::init.
    pub fn open() -> Result<WinMic, String> {
        // SAFETY: COM calls on this thread (MTA, win::init); the mix format is
        // read, copied and freed here.
        unsafe {
            let devices: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL).map_err(err("devices"))?;
            let device = devices
                .GetDefaultAudioEndpoint(eCapture, eConsole)
                .map_err(|_| "microphone: no recording device (Settings > System > Sound > Input)".to_string())?;
            let client: IAudioClient = device.Activate(CLSCTX_ALL, None).map_err(err("activate"))?;
            let format = client.GetMixFormat().map_err(err("mix format"))?;
            let f: WAVEFORMATEX = *format;
            let sub = (f.wFormatTag == WAVE_FORMAT_EXTENSIBLE && f.cbSize >= 22)
                .then(|| (*(format as *const WAVEFORMATEXTENSIBLE)).SubFormat);
            let ready = sample_type(f.wFormatTag, f.wBitsPerSample, sub).and_then(|sample| {
                let converter = Converter::new(f.nSamplesPerSec, f.nChannels)?;
                client
                    .Initialize(AUDCLNT_SHAREMODE_SHARED, 0, BUFFER_100NS, 0, format, None)
                    .map_err(err("initialize"))?;
                Ok((sample, converter))
            });
            CoTaskMemFree(Some(format as *const _));
            let (sample, converter) = ready?;
            let capture: IAudioCaptureClient = client.GetService().map_err(err("capture client"))?;
            Ok(WinMic {
                client,
                capture,
                sample,
                channels: f.nChannels as usize,
                converter,
                running: false,
            })
        }
    }

    /// Everything the device holds, converted.
    fn read(&mut self) -> Result<Vec<i16>, String> {
        let mut out = Vec::new();
        // SAFETY: each buffer is read only between GetBuffer and ReleaseBuffer,
        // for the frames GetBuffer reported, in the mix format's sample type.
        unsafe {
            while self.capture.GetNextPacketSize().map_err(err("packet"))? > 0 {
                let mut data = std::ptr::null_mut();
                let mut frames = 0u32;
                let mut flags = 0u32;
                self.capture
                    .GetBuffer(&mut data, &mut frames, &mut flags, None, None)
                    .map_err(err("buffer"))?;
                let n = frames as usize * self.channels;
                let silent = flags & AUDCLNT_BUFFERFLAGS_SILENT.0 as u32 != 0;
                match self.sample {
                    _ if silent || data.is_null() => self.converter.push_f32(&vec![0.0; n], &mut out),
                    Sample::F32 => self
                        .converter
                        .push_f32(std::slice::from_raw_parts(data as *const f32, n), &mut out),
                    Sample::I16 => self
                        .converter
                        .push_i16(std::slice::from_raw_parts(data as *const i16, n), &mut out),
                }
                self.capture.ReleaseBuffer(frames).map_err(err("release"))?;
            }
        }
        Ok(out)
    }
}

impl Microphone for WinMic {
    fn start(&mut self) -> Result<(), String> {
        if self.running {
            return Ok(());
        }
        // SAFETY: a stopped client; Reset drops anything from before.
        unsafe {
            let _ = self.client.Reset();
            self.client.Start().map_err(err("start"))?;
        }
        self.converter.reset();
        self.running = true;
        Ok(())
    }

    fn take(&mut self) -> Result<Vec<i16>, String> {
        if !self.running {
            return Ok(Vec::new());
        }
        self.read()
    }

    fn stop(&mut self) -> Result<Vec<i16>, String> {
        if !self.running {
            return Ok(Vec::new());
        }
        let rest = self.read();
        self.running = false;
        // SAFETY: a started client.
        unsafe { self.client.Stop() }.map_err(err("stop"))?;
        rest
    }
}

impl Drop for WinMic {
    fn drop(&mut self) {
        if self.running {
            // SAFETY: a started client; never leave the microphone on.
            let _ = unsafe { self.client.Stop() };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mix_formats_map_to_a_sample_type() {
        assert_eq!(sample_type(WAVE_FORMAT_IEEE_FLOAT, 32, None), Ok(Sample::F32));
        assert_eq!(sample_type(WAVE_FORMAT_PCM, 16, None), Ok(Sample::I16));
        assert_eq!(
            sample_type(WAVE_FORMAT_EXTENSIBLE, 32, Some(SUBTYPE_FLOAT)),
            Ok(Sample::F32)
        );
        assert_eq!(
            sample_type(WAVE_FORMAT_EXTENSIBLE, 16, Some(SUBTYPE_PCM)),
            Ok(Sample::I16)
        );
        assert!(sample_type(WAVE_FORMAT_EXTENSIBLE, 32, None).is_err());
        assert!(sample_type(WAVE_FORMAT_PCM, 24, None).is_err());
        assert!(sample_type(2, 16, None).is_err());
    }
}
