# Freefall for Windows

The Windows client: the shared Rust core (`../core`) plus real Windows
backends. Two programs talk to the brain over the loopback WebSocket like the
macOS app does: `freefall-app`, the tray app most people use (see
[The tray app](#the-tray-app)), and `freefall-windows`, the command line below.

```
freefall-windows [--brain ws://127.0.0.1:8765/v1/session] [--text "..." | --voice] [--speak]
                 [--mode dry-run|background|guide|drive] [--private APP] [--seconds N]
freefall-windows --fake ...      # fake backends, any OS: nothing captured or touched
```

Dry-run is the default. Full screen is the default capture scope; `--private
APP` (the executable name, e.g. `notepad`) binds the session to the topmost
running instance of that app (pid plus process creation time). The client
prints what it shares before the first frame, and Windows draws its yellow
capture border around it while the run lasts. Esc twice stops everything.

Command results and replies go to stdout. The exit status is 0 when the task
is done, when you stopped it with Esc twice, or when there was no `--text`
(a connection check); 1 when the brain stopped the task, `--seconds` ran out
first or the run failed (no brain, for one), with the reason on stderr; 2 for bad arguments, including a blank
`--text`. The Linux client (`freefall-linux`) shares this runner.

If every build script fails on Windows with `LNK1104: cannot open file
...build_script_build-*.exe`, the checkout path is too long: files under
`clients\target` add about 130 characters, and the linker cannot open paths
over 260. Clone to a shorter path, or point Cargo at a short folder for the
session:

```powershell
$env:CARGO_TARGET_DIR = "C:\ft"
```

## What each part does

| Part | Windows API | Decisions (tested on any OS) |
|---|---|---|
| Process identity, window list | `OpenProcess` + `GetProcessTimes` (exited processes refused), `EnumWindows`, `IsWindowVisible`, `IsIconic`, `DWMWA_CLOAKED`, `DWMWA_EXTENDED_FRAME_BOUNDS` | `winlist.rs` |
| Capture, full screen | Windows.Graphics.Capture monitor item, D3D11 staging readback, WIC JPEG | `frame.rs` (crop, downscale to 1920 wide) |
| Capture, Private mode | one capture item per top-level window of the target, composited on black; no window or a failed window capture means no frame; `Frame.owner` is the target | `frame.rs` (composite), `winlist.rs` (paint order) |
| Accessibility | `IUIAutomation`, `ElementFromHandleBuildCache` on the target's windows, one cache request (control view, subtree) | `uia.rs` (`to_ax`, rect mapping, re-locating an element) |
| Secure fields | `IsPassword` cached; the value is never in the cache request and is read afterwards for plain fields only, never for a password field or under one; a password field is never acted on by element | `uia.rs` (`reads_value`, `plan_act`) |
| Act, background | `InvokePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ValuePattern.SetValue`, `SetFocus`; raw lines as messages posted to the target's own windows (`WindowFromPoint` checked against the target; keys go to the target thread's focus window, or, when Windows reports none because the app is in the background, its caret window, active window, then topmost window). The pointer never moves. Shortcuts with modifiers need drive mode. | `uia.rs` (`plan_act`), `background.rs`, `winlist.rs` (`first_window`) |
| Act, drive | `SendInput`, every record tagged `EVENT_TAG` in `dwExtraInfo`; typed text goes one character per call with a 15 ms pause (one burst lost and repeated characters in Windows 11 Notepad, public #939), shorter for lines over 801 characters so all pauses of a line stay within 12 s (6 ms at the 2,000-character cap); before each character after the first, a user key or button press, a scroll, lost hooks, a held modifier or another window in front stops the line and lets go of held keys; refused while the user holds left or right Shift, Ctrl, Alt or Win (keys the agent holds itself are left out); in Private mode every point and press must be on the target's window and keys go out only while it is in front; punctuation through `VkKeyScanExW` on the foreground layout | `keys.rs` (`drive`, `pace_typing`, `modifier_guard`, `require_on_target`) |
| Held keys and buttons | what the agent holds (`hold control`, `hold mouse`) is tracked and let go of on Esc twice, takeover, `release all`, a `SendInput` that Windows cuts short (including a character left half typed) and exit; `computer.input.nack` lists what was released | core `plan::Held`, `Input::release_all`; `keys.rs` |
| Esc twice, takeover (a click, a key or the wheel; moving the mouse only while the agent drags) | `WH_KEYBOARD_LL` and `WH_MOUSE_LL` on their own thread, never swallowing input; the session polls them between brain messages and before every command; if the hook loop fails (`GetMessageW` returns -1) the session stops as if Esc was pressed twice | `hooks.rs`, core `safety.rs`, `session.rs` (`poll_user`) |
| Ctrl+C, closing the console | `SetConsoleCtrlHandler`: the first Ctrl+C or Ctrl+Break stops the run as Esc twice does (held keys let go of, microphone off); a second one ends the process; closing the console window waits half a second for held keys to be let go of | `win/monitor.rs` (`console_ctrl`) |
| Push to talk | the keyboard hook sees Ctrl+Space (either Ctrl) held, the agent's own tagged keys never count; after 300 ms the keys' real state (`GetAsyncKeyState`) is checked too, so a release the hooks missed still ends the talk | core `voice::TalkKeys`; `hooks.rs` (`talk_key`) |
| Microphone | WASAPI shared mode on the default recording device, started only while you talk (Windows shows its microphone indicator only then); float32 or PCM16 mix formats, downmixed and resampled to PCM16 24 kHz mono | core `voice::Converter`; `win/mic.rs` (`sample_type`) |
| Spoken replies | SAPI `ISpVoice`, the system voice, on this computer; replies are plain text (`SPF_IS_NOT_XML`), so a reply cannot change the voice or play a file; talking or Esc twice silences it | core `runner.rs`; `win/speech.rs` |

Esc twice stops the session in every mode. Takeover (user input interrupting
the agent) applies while commands run or the agent holds a key or button,
and not in background or guide mode, as in the macOS app: the rest of the
batch never runs and held keys are let go.

Esc twice may not reach Freefall while a window running as administrator
has focus: Windows does not pass input meant for an elevated window to a
non-elevated process's hooks. Click a normal window first, or close the
terminal running `freefall-windows`. The client says so before the first frame.

Drive mode asks first. With `--mode drive`, `freefall-windows` says what
drive does (your real mouse and keyboard, how to stop it, that a line the
safety check would ask about is refused) and runs only after you type
`drive` in the terminal. Nothing connects before that. From a script, a pipe
or a file it is always refused, so no program can answer for you; there is
no flag that skips the question. The brain must allow it too: it gives drive
to the app that started it, or to any client when your Freefall config
(`~/.config/freefall/config.toml`, which a cloned repo's config cannot
change) has `drive_allowed = true`. A brain that does not allow it closes
the session at once and the client says where to allow it.

Voice, as on the Mac: with `--voice`, hold Ctrl+Space, say the task, let go.
What you said goes to the brain, which turns it into text with its
speech-to-text (`stt` in your Freefall config; OpenAI's by default, which
needs an OpenAI key) and runs it. Talk
again for the next task; Esc twice ends the run. One talk is at most two
minutes. The microphone is opened when the run starts, so a missing or
blocked one is said at once (Settings > Privacy & security > Microphone >
"Let desktop apps access your microphone"), and records only while the keys
are held. Ctrl+Space also reaches the app in front, as the hooks never
swallow keys. With `--speak`, the brain's replies are read aloud by the
Windows system voice (Settings > Time & language > Speech); talking again
or Esc twice cuts it off. `--voice` and `--text` cannot be used together.

On a real Windows 11 desktop so far: keys the agent holds are left out of the
modifier guard and let go of, and a drive point outside the target is
refused in Private mode (`tests/e2e_windows.rs`). Takeover and Esc twice
during a real drive batch are tested with fakes on any OS.

The session sends `platform: "windows"` in `session.create`, so the brain plans
ctrl shortcuts (`cmd` is the Windows key there), the safety gate confirms
Shift+Delete and checks other combos for risk, and typed text goes through
the Windows shell deny rules.

Coordinates: the client is per-monitor DPI aware (v2), so global points are
physical pixels and every display reports scale 1. Full-screen capture shows
the monitor with the window in front, and stays on it while the desktop or the
taskbar is in front. At startup, `--private APP` picks the monitor
showing the largest part of the app's topmost visible window. It stays on
that monitor for the session. If you move the app to another monitor, start
a new session there.

## The tray app

`freefall-app` puts Freefall in the notification area, as the macOS app sits
in the menu bar. It has no console window.

- **First start: setup in three steps.** (1) The model: OpenRouter, OpenAI,
  Anthropic, Gemini, DeepSeek, Local (Ollama, no key) or Demo (a scripted
  dry run, no key, no network), with its key and, optionally, an OpenAI key
  for speech to text and the safety check. "Check and save" asks the
  company's own API with one read-only request (its models list, or
  OpenRouter's key info), as the macOS app does; a refused key is not saved. "Save without checking" is there for when the check
  cannot reach it. (2) What is shared: the companies that receive the
  screen, voice and app text, named before anything is sent; "I agree" is
  remembered per company, and a new company asks again. (3) How to talk,
  "Speak replies aloud" and "Start JARVIS when I sign in".
- **Keys** live in Windows Credential Manager (Windows Credentials > Generic,
  `Freefall:OPENAI_API_KEY` and so on), never in a file. Only the chosen
  model's key and the OpenAI key go to the brain, in its environment.
- **The brain** is started by the app (`python -I -m freefall.cli serve` on
  loopback, from the installer's Python or `FREEFALL_PYTHON`), with a random
  owner token so that this app, and no other program, may use drive mode
  there. It is stopped when the app quits. A brain already listening on the
  port is used as it is, without keys or token. Its output goes to
  `%LOCALAPPDATA%\Freefall\Logs\brain.log`; when it fails to start, the app
  says why in one line with keys and the token blanked out. The app's own log
  (`app.log`, next to it) has states and errors, never keys or what you said.
- **Talking:** hold Ctrl+Space, or click the icon and type. With Settings'
  "Hold Ctrl+Space to talk" unticked (`push_to_talk: false`, read when the
  app starts), Ctrl+Space is never watched and stays the other apps' own;
  talking is then by the wake word: say "Jarvis" and the task
  (`jarvis/jarvis_ears.py`, a local listener that hands tasks to the
  running brain). Its sign at the top middle of the screen shows that it listens: bars that
  move with the microphone, then Listening, Understanding and what it
  understood, or why it could not. Window commands ("keep File Explorer on the
  right side", "put the browser on the left", "move this to the other screen",
  "maximize this", "minimize this", "close File Explorer") run in the
  listener at once, without a model, a key or a click
  (`jarvis/jarvis_windows.py`, which must be next to it); a window that is
  not open goes to the model. Closing asks the app as its X does, so unsaved
  work still brings up the app's own question. "open YouTube and search for X",
  "search for X on Google" and "go to YouTube" open by their address
  (`jarvis/jarvis_links.py`), "in screen 1", "on the second screen", "in the HP
  monitor", "left side" or "left side in the second screen" after it puts the
  window there ("open VS Code in left side" goes next to the window just put on
  the right side), "use the second screen" opens everything there from then on
  ("use both screens" ends that), and `%LOCALAPPDATA%\JARVIS\names.json` holds names of
  your own as the recogniser writes them, with the page or app each one opens.
  "play the fish curry video", "open My Channel and play a video" open the
  video itself (`jarvis/jarvis_videos.py`): its name goes to YouTube's search or
  the channel's page, and the title is matched by its sounds, in Telugu or
  English letters. Only when it is not found does the model look for it on the
  page. A new task takes the place of one
  that still runs.
- **At once, without a model** (`jarvis/jarvis_controls.py`, next to the
  others). On the YouTube video: "skip the ad", "pause the video", "play the
  video", "next video", "full screen", "forward 30 seconds". The video's own
  buttons are pressed through UI Automation, so the browser may be on either
  screen and keeps no focus; that needs `pip install comtypes==1.4.13` in the
  listener's Python, and without it those go to the model. Also "volume up",
  "volume 40", "mute"; "VS Code left, browser right", "DaVinci on the laptop
  and the browser on the HP", "swap the screens"; "what time is it", "battery",
  "what is on my screens" (answered aloud with Windows' own voice); "close all
  browsers", "show desktop", "take a screenshot", "lock the computer"; and "do
  it again". Everyday ones work in Telugu too. When JARVIS asks something back,
  say "Jarvis" and the answer.
- **Only after his name.** Speech without "Jarvis" is dropped as sound, before
  anything reads its words, and the sign does not move. Other words sound like
  the name at times: the 1.6 seconds before it are then read first, and only
  when the name is in them does the sign move and the sound stop, about a
  second after the name. After "Jarvis" alone he
  waits 8 seconds for the request. (Without the files of `jarvis_name.py`,
  below, each sentence has to be read to find the name in it.)
- **The sound waits.** When a song or a video plays, "Jarvis" pauses it, also
  in the middle of a sentence; it plays on from the same place once JARVIS has
  the whole request (`jarvis/jarvis_quiet.py`: Windows' own media control, and
  mute for a program without one). "Pause the video" leaves it paused, and so
  does asking for another video. The name is heard over the song by
  `jarvis/jarvis_name.py` with a small network of our own (`jarvis_name.npz`)
  on top of Google's speech embedding (Apache-2.0): put `melspectrogram.onnx`
  (sha256 `ba2b0e0f...`) and `embedding_model.onnx` (`70d16429...`) from
  openWakeWord's v0.5.1 release in a folder `name` next to the listener. The
  listener's Python needs `winrt-runtime`, `winrt-Windows.Media.Control`,
  `winrt-Windows.Foundation`, `winrt-Windows.Foundation.Collections` and
  `winrt-Windows.Storage.Streams` 4.2.1 (4!10.0.28000.3231), `psutil==7.2.2`
  and, with `--no-deps`, `pycaw==20260927`. Without the packages nothing is
  paused; without the files the name is heard only after a silence.
- **Reading ahead** (`jarvis/jarvis_ears.py`, `Sentence` and `silence`): the
  request is read at the first short stop, 0.3 s after the last word, or 0.5 s
  with a speech server that needs 0.9 s or more. Its words decide how long a
  silence ends it: 0.3 s after the name alone, "stop" or "volume up"; 0.7 s
  after a whole request; 1.6 s when its end is missing ("open Notepad and").
- **A busy PC** (`faster_reader`, `window`, `Fast` in `jarvis/jarvis_ears.py`).
  Measured with a build and two Android emulators running, on a 4-core laptop:
  the speech server needed 8.7 s for one 3 s sentence, and a request is read
  two to four times. Three things, each on its own:
  - The speech server and the listener run at high priority: 8.7 s became 4 s.
    It is set again every minute, for a server that starts later.
  - The server is told how much sound to work through (`audio_ctx`): what was
    said and 3 s more, not its whole 16 s. 4 s became 1 to 2 s. With 1 s or 2 s
    more Whisper at times writes one sentence over and over; when it still
    does, the sentence is read again with the whole window.
  - With `%LOCALAPPDATA%\JARVIS\speech.json` (`{"program": a whisper.cpp
    server built for the graphics chip, "model": ..., "hint": names}`) the
    listener starts that server on port 8179 and asks it first: 0.4 to 1.9 s
    for `small.en` on an NVIDIA MX250 (2 GB), whatever the processor does. Its
    first answer after a start can take over a minute, so it is asked only
    after it has answered once; when it is silent for 6 s the processor's
    server reads the sentence and this one is started anew. `large-v3-turbo`
    is too much for that chip (3 to 9 s).
- **A plain question** (`jarvis/jarvis_answers.py`): "Jarvis, how many grams
  are in a pound?" needs neither the screen nor the internet, so the listener
  asks the model the app is set to directly, as text, and speaks the answer:
  1.1 to 1.5 s measured with `claude-haiku-5-5`, where the app's way (look at
  the screen, plan, check) takes 6 s or more. Only English questions that
  begin like one ("what", "who", "how", "explain") and name nothing of this PC
  ("this", "my", "the screen", "open", "today", "weather"); the model answers
  `LOOK` for what it would have to look up, and that, a refusal, a timeout of
  8 s or no answer all send the request to the app as before. Needs
  `pip install anthropic` in the listener's environment and an Anthropic model
  chosen in the app; the key is read from Windows Credential Manager per
  question. The package takes 20 s to load on a quiet PC and over 2 minutes on
  a busy one, so it is loaded in the background at start and questions go to
  the app until it is in ("quick answers are ready" in the log).
  When the service cannot be reached at all, JARVIS says "I cannot reach the
  internet right now" after 3 s for each of its addresses, and does not hand
  the question to the app, which would wait 20 s more to find the same.
- **Notifications, read out** (`jarvis/jarvis_notices.py`): "Jarvis, read my
  notifications", "any new messages?", "what did I miss?" says what Windows
  still has in its notification centre, the newest first: the program (for
  a page's notification the page: WhatsApp, Gmail), then its text; 5 are read
  and the rest is counted. Asked again, only what came since; "read all my
  notifications" says the last 2 days again. It reads Windows' own database
  of them (`wpndatabase.db`), never writes it, and logs nothing of it. On
  request only: JARVIS never reads a message out by itself.
- **Messages and mail** (`jarvis/jarvis_people.py`): "Jarvis, send a WhatsApp
  message to Ravi saying I will be late", "message Ravi that ...", "send an
  email to Ravi about the invoice saying it is paid". JARVIS writes it and
  the user sends it: the chat opens in WhatsApp in the browser
  (`web.whatsapp.com/send`), the mail in the PC's mail program (`mailto:`),
  with the text in it; JARVIS reads it back, and it goes only on "Jarvis,
  send it" within 3 minutes, and only while that window is in front (Enter
  in the chat, Ctrl+Enter in a mail). "Jarvis, don't send it" or "stop"
  leaves it written and unsent. Who is who is in
  `%LOCALAPPDATA%\JARVIS\people.json`, by hand or by voice: "Jarvis, Ravi's
  number is 98765 43210" (10 digits get 91 in front), "Jarvis, Ravi's email
  is ravi at example dot com"; JARVIS says back what it kept. English only.
  Not yet tried with a real chat or a real mail.
- **The Android phone** (`jarvis/jarvis_phone.py`), over `adb` from the
  Android tools on this PC: "Jarvis, call Ravi" (the number from
  `people.json`, or said), "hang up", "answer the call", "phone battery",
  "phone volume up", "mute my phone", "lock my phone", "take a photo on my
  phone", "screenshot of my phone", "next song on my phone", "open WhatsApp
  on my phone" (any app on the phone, by its name), "type ... on my phone",
  "send an SMS to Ravi saying ..." (written there; he taps send). Once: on
  the phone, Developer options > USB debugging on, plug it in, tap Allow.
  After "Jarvis, connect my phone without the cable" it works over Wi-Fi
  until the phone restarts. An emulator is never used as the phone. Not yet
  tried with a real phone.
- **Only his voice** (`jarvis/jarvis_speaker.py`): "Jarvis, learn my voice",
  then "Jarvis" and a short request ten times; nothing of that is done, each
  is kept as a sound file in `%LOCALAPPDATA%\JARVIS\voice`. From them: a
  picture of his voice (256 numbers from WeSpeaker's ResNet34 speaker
  network), and from then on a request is done only when its sound is like
  it, compared beside the reading so nobody waits for it (on a busy PC at
  most 1 s; not known by then, the request is done). Tried with two
  Windows voices: the learned one 0.92 alike, the other 0.21 to 0.28, where
  0.45 is asked for. "Jarvis, listen to everyone" ends it (done whoever says
  it, so a cold never locks him out; "stop" is too), "Jarvis, listen only to
  me" starts it again, "Jarvis, forget my voice" deletes picture and sound
  files. A filter, not a lock: a recording of his voice passes. The same
  samples tell how sure the name spotter is of the name in his voice; when
  it is less sure of him than of the voices it was taught with, it speaks up
  sooner (a setting; the network itself is not taught anew). Needs
  `voxceleb_resnet34_LM.onnx` (sha256 `7bb2f06e...`, 26 MB) from
  `huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM` as
  `speaker\speaker.onnx` next to the listener; without it "learn my voice"
  says so. Nothing of it leaves the PC. Not yet tried with his real voice.
- **A second reading on the internet** (`jarvis/jarvis_online.py`), only with
  a key: `python jarvis_online.py` asks for it, tries it and keeps it in
  Windows Credential Manager (`JARVIS:SPEECH_KEY`). A sentence that is for
  JARVIS (the name was read in it, or he waits for it, or it is dictated)
  then goes to Groq's `whisper-large-v3-turbo` at the moment this PC starts
  to read it. This PC sure of its own reading: that one is done, nothing
  waits. Not sure, or one sentence over and over: the internet's reading
  counts when it is surer and English. This PC's reader gone: the internet's
  alone. Never other speech in the room, and never the pieces read to find
  the name. At most 15 a minute; after a refusal a minute's rest. "Jarvis,
  read only on this PC" and "Jarvis, read on the internet too" switch it;
  `internet.json` can name another service of the same form. Not yet tried
  with a real key: how sure the service says it is (`avg_logprob`) is taken
  from its documentation.
- **Editing in DaVinci Resolve** (`jarvis/jarvis_resolve.py`), only while
  Resolve is the window in front: each request presses the key Resolve itself
  has for it in its default keyboard layout (Blackmagic's shortcut sheet), so
  it is done at once. "Cut here" (Ctrl+B), "delete this clip" (closes the
  gap) or "... and leave the gap", "trim the start", "trim the end", "ripple
  trim the start", "play", "pause", "play backwards", "go to the beginning",
  "next clip", "previous clip", "forward 5 seconds", "back 10 seconds", "next
  frame", "3 frames back", "select this clip", "select everything after
  here", "mark in", "mark out", "clear in and out", "add a marker", "add a
  transition", "redo" (Ctrl+Shift+Z there, not Ctrl+Y), "zoom in", "zoom
  out", "show me the whole timeline", "blade tool", "pointer", "trim mode",
  "snapping", "disable this clip", "insert", "overwrite", "append to the
  end", "new timeline", "new bin", "import media", and the pages: "go to the
  color page", "edit page", "cut page", "deliver page". "Again" repeats the
  last one. Several in one sentence are done one after the other, when every
  part is one: "cut here, forward 5 seconds and cut again", "mark in, forward
  10 seconds, mark out" (8 at most; with a part that is no edit, nothing of
  it is done here). "Play" alone, while a song waits for JARVIS, is for the song;
  "play the timeline" is always Resolve. The keys go to whatever in Resolve
  has the keyboard, so with the cursor in a text box a letter is typed
  there; with another layout chosen in Resolve the keys are not these. Not
  yet tried in a real Resolve window.
- **The window in front, without a model**: "select all", "copy this",
  "paste", "cut", "undo", "redo", "save", and "delete them" after "select
  all"; "open the recycle bin" and "empty the recycle bin", which deletes for
  good and does not ask.
- **Every day, without a model** (the files are in `%LOCALAPPDATA%\JARVIS`,
  on this PC only):
  - *Reminders, timers, alarms* (`jarvis_diary.py`, `reminders.json`): "remind
    me at 6 PM to call Anna", "every day at 9 PM", "set a timer for 10
    minutes", "wake me up at 6", "what are my reminders", "cancel the timer";
    also in Telugu. One that came due while the PC was off is told at the next
    start. An alarm rings until something is said to JARVIS.
  - *Notes and sums*: "note down buy onions", "read my notes", "what is 20
    percent of 1500".
  - *Dictation*: "type what I say" (or "start typing in Telugu") types each
    sentence into the window in front, and only into that one, until "stop
    typing". "New line" and "delete that" work; the name is not needed.
  - *The user's own words and work modes* (`jarvis_habits.py`): "when I say
    kitchen, open my channel"; "save this as editing mode", then "start editing
    mode" puts the same windows in the same places.
  - *Files* (`jarvis_files.py`): "open my latest video", "open the last
    screenshot", "find the file budget 2026". Only documents, pictures, sound
    and video are opened. `folders.json` names more folders.
  - *The weather and the morning* (`jarvis_morning.py`): "my city is Guntur"
    once, then "weather" or "good morning". Only the city's name is sent, to
    open-meteo.com.
  - *The video in front*: "close YouTube", "speed 1.5", "subtitles on", "play
    it from the beginning".
  - A Telugu question is answered in Telugu; aloud when `telugu-voice.json`
    names a voice (`jarvis_voice.py`).
- **Telugu.** Whisper's English model hears the name; a second recogniser
  (`jarvis/jarvis_telugu.py`: a NeMo conformer, `model.int8.onnx`, in the
  folder `JARVIS_TELUGU_MODEL` names) writes the Telugu, also on this PC.
  Everyday requests ("బ్రౌజర్ ఓపెన్ చేయి", "ఫైల్ ఎక్స్‌ప్లోరర్ కుడి వైపు పెట్టు",
  "కిందకి స్క్రోల్ చేయి", "ఆపు") are done at once; any other goes to the model in
  Telugu. It needs `pip install --no-deps onnx-asr==0.12.0 onnxruntime==1.32.0`
  in the listener's Python; without them, or without the model, JARVIS
  understands English only.
- **The pill and the sign.** The app's own pill at the
  bottom of the screen says Listening, Thinking, Working, Waiting for you,
  Done or Stopped, and the brain's replies show above it. The pill is left out
  of screen captures (`WDA_EXCLUDEFROMCAPTURE`), never takes focus and lets
  clicks through.
- **Opening.** `open "name"` (typed, said or written by the model) finds the
  app in the Start menu's list, a home folder (Downloads, Documents, ...),
  "the browser", an open window with that name in its title, or a well-known
  site ("WhatsApp" without the app is WhatsApp Web). An app that is open
  comes forward instead of starting twice. Ctrl+L, or an address with
  Return, goes to the window in front only when that is a browser or File
  Explorer; else the model is told to open the address instead. A misheard name opens the one app
  that is nearly the same ("Flame Explorer" is File Explorer); a name nothing
  has goes to the model. Only http, https and plain mailto addresses are
  opened, never file:, script or app schemes (`core/src/open.rs`,
  `src/open_names.rs`, `win/open.rs`).
- **Risky steps ask.** A step the safety check asks about opens "JARVIS
  asks first", always on top. "Don't allow" is the default button, and no
  answer within the countdown (the brain's, or Settings' 1 to 30 s, whichever
  is shorter) is no. Stop, or Esc twice, answers every open question no.
  In `~/.config/freefall/config.toml`, `confirmations = false` turns the
  questions off except the one before an app, window or tab is closed, and
  `ask_before_closing = false` with it turns that one off too: then nothing
  asks. What the gate blocks stays blocked.
- **Esc twice** stops a running task, a talk or a question. With nothing
  running, Esc is yours: it does not restart anything.
- **The menu** (right click): Ask, Stop, Mode (Dry run, Background, Guide,
  Drive), what JARVIS may see (whole screen or one app: Private mode),
  Speak replies aloud, Model and keys, Settings, the brain's log, Check for
  updates, Start when I sign in (the user's own Run key, no administrator
  rights), Run setup again, Quit. Drive mode asks once, with the word `drive` typed in a form.
  The Demo model offers only Dry run and Guide.
- **One app per user:** starting it again opens the ask box in the running one.
- **A lost brain** is tried again at 0.5, 1, 2, 4 and 8 s, then the menu offers
  "Try connecting again". With nothing to do for 5 s the screen capture
  closes, and Windows' yellow border with it, until the next request.
- **Updates,** only when asked ("Check for updates"). The brain asks GitHub
  once (`freefall update check`); an offered release is downloaded only after
  "Download and install" (`freefall update download`). The brain checks the
  release's manifest against the Ed25519 key shipped in this build, never
  goes back a version, and keeps the installer only when its size and SHA-256
  match the manifest. The app then runs only an `.msi` the brain kept in
  `%LOCALAPPDATA%\Freefall\Updates` under the manifest's name. If the manifest
  names a publisher, the installer's Authenticode signature must also be valid
  and made by exactly that publisher (WinVerifyTrust, the whole chain checked
  for revocation). The app then starts Windows Installer and quits, with its
  brain, so their files can be replaced; the installer's last page starts it
  again. Links it opens are GitHub pages over HTTPS only. The releases asked
  for are this project's (`FEED_REPO` in `src/freefall/update.py`), and the
  key is this project's own (`src/freefall/update_keys.json`, public half).
  Its private half is in Windows Credential Manager of the PC that makes the
  releases (`JARVIS:UPDATE_SIGNING_KEY`) and nowhere else, not on GitHub.
  `python packaging/sign_update.py sign --msi Freefall-windows-x64.msi
  --version 0.4.0` writes `freefall-update.json` and its `.sig` beside the
  MSI, after proving that a build accepts them; upload both to the release
  with the MSI. `sign_update.py backup --to <file>` makes the copy to keep:
  without the key no later update can be signed. A JARVIS built before
  2026-12-23 has no key: it says so, offers the releases page, and has to be
  replaced by hand once.
- **Signing out, shutting down, or an installer that needs its files**
  (Restart Manager) ends the session and the brain first. An installer that
  closed the app starts it again afterwards.

Settings are in `%APPDATA%\Freefall\settings.json`. The app's manifest
(`app.manifest`, embedded by `build.rs`) gives its forms the Windows 10/11 look
and sharp text on every monitor.

## Tests

```
make test-windows      # every decision above, on any OS
make check-windows     # the real backends type-check for x86_64-pc-windows-msvc, warnings denied
make test-clients      # plus the real brain: tests/brain_platform.rs checks ctrl is planned for this client
```

`tests/e2e_windows.rs` runs on a real Windows desktop only (the
`windows-latest` CI job sets `FREEFALL_WINDOWS_E2E=1`): it starts the brain
with a scripted fake model and the fixture app (`src/bin/fixture.rs`: a Name
field, a Password field holding a known secret, a button), binds to the
fixture in Private mode, types into the field and presses the button through
UI Automation, and checks that the fixture saw the press, the secret never
appeared in any tree, every read and frame was the fixture's, a full-screen
frame is a JPEG of one display, and the hooks turn the user's Esc
twice into a stop while ignoring the agent's own tagged Esc. A Drive session
in Private mode, with the user's yes, clicks the field, types and clicks the
button with real input (SendInput, not UI Automation); the brain never lets a
scripted model act in Drive, so that test plays the brain itself.

`tests/voice_windows.rs` records from the real microphone for under a second
and says one line aloud, so it runs only with `FREEFALL_WINDOWS_AUDIO=1`: the
microphone gives 24 kHz mono only while started, and the system voice stops
at once and reads markup as text. The voice run itself (talk keys, audio
frames, the brain's reply, Esc twice while talking) is tested on any OS with
a fake microphone and speaker against the real brain (`core/tests/brain_e2e.rs`).

`tests/forms_windows.rs` opens the confirmation form on the desktop, so it
runs only with `FREEFALL_WINDOWS_UI=1`: no answer within the countdown is no,
and Enter is "Don't allow". The app's session loop (asked confirmations,
reconnecting, push to talk, Esc twice with nothing running, the idle capture
pause) is tested on any OS with a scripted brain (`core/tests/app_fake.rs`);
starting, restarting and stopping the real brain is `tests/brain_supervisor.rs`.

`tests/update_windows.rs` runs the app's update code against a fake GitHub
on 127.0.0.1 (`tests/fake_github.py`) with a key made for the run: the real
brain finds a newer release and downloads it (an empty, unsigned MSI), and
the download is refused, leaving no file, once the served installer changes.
Nothing is installed. It needs `FREEFALL_PYTHON`.

## What has run on real Windows

On a Windows 11 desktop: every unit test; from `tests/e2e_windows.rs`, the
background session through UI Automation, the Drive session with real
clicks and typing, the full-screen capture, and drive mode's held keys and
refused off-target click; the system voice from `tests/voice_windows.rs`;
`tests/forms_windows.rs`; `tests/update_windows.rs`; and the tray app with
the real brain (setup, a task, quit). The MSI was built with
`packaging/build-msi.ps1`, passed `packaging/check-msi.ps1` (install, the
checks, uninstall, the checks), and installed: the installed tray app ran
setup, started its own brain from `C:\Program Files\Freefall\brain\python`,
connected, and quit when Windows asked it to end the session.

Not yet: the Esc-twice hooks test on that desktop (its runs there were
stopped by hand before it finished; CI runs it).

## Packaging

This fork shows itself as **JARVIS**: the Start menu entry, Apps and
features, the tray tooltip and menu, and every window say JARVIS, with the
icon `assets/jarvis.ico`: a cyan ring around voice bars (drawn by
`assets/draw_icon.py`, with a bolder one for 16 to 32 px, and packed by
`assets/make_ico.py`). The tray draws it (`overlay_model::icon_bgra`, a gold
dot while it works, grey while offline), `build.rs` puts it in both
programs, and the installer uses it for the Start menu and Apps and features.
Inside, the names stay Freefall's: the install folder, `%APPDATA%\Freefall`,
the Credential Manager entries, the sign-in Run value and the window
classes, so an installed Freefall upgrades in place and keeps its keys.

`packaging/build-msi.ps1` builds `JARVIS-<version>-x64.msi` (WiX 5, pinned):
the tray app and the terminal client in `bin\` (added to PATH), the
python.org Windows embeddable Python in `brain\python\` (version and SHA-256
pinned in the script), the brain and its dependencies next to it, and two
launchers for a terminal: `freefall-brain.cmd` starts the brain on loopback,
`freefall.cmd` asks for tasks.

- **What a user sees.** The installer shows the license, its progress and a
  last page that says where JARVIS was installed, with "Start JARVIS now"
  ticked (WiX's UI and Util extensions, pinned to the WiX version; the app
  starts as the user, never elevated). The Start menu entry "JARVIS" (all
  users) starts the tray app, which starts the brain itself. Apps and features
  lists JARVIS, with its icon and links to the project and its issues, and removes it;
  removing it also deletes the remover's "Start when I sign in" entry (the
  app runs once as that user with `--forget-sign-in`), and an upgrade keeps
  it.
- **For a terminal,** `freefall.cmd` first says that it plans each task and
  shows what it would do, and does not click or type. It starts the brain in
  its own minimized window through
  `freefall-brain.cmd`, unless a brain already answers. It waits up to a
  minute for the connection check to pass (`freefall-windows --fake` with no
  task: fake backends, so the check installs no input hooks and captures no
  screen), then asks for tasks and runs each one with `freefall-windows` in
  dry-run. `cmd.exe` runs both launchers; the build writes them with CRLF
  line ends.
- **Install check.** The `msi` CI job and the release job run
  `packaging/check-msi.ps1` on the runner after the build. It installs the
  MSI silently and checks the Apps and features entry (name, version,
  publisher, uninstall command), the Start menu entry and its target (the
  tray app), the installed files, and that the installed brain imports. Then
  it sets this user's sign-in entry as the tray app does, uninstalls, and
  checks that the entry, the Start menu entry, the folder and the sign-in
  entry are gone.

- **Signed Python.** Windows Smart App Control, which runs only signed or
  reputable code, blocked the unsigned `_asyncio.pyd` and `_overlapped.pyd` of
  the earlier standalone CPython, so the brain could not start (public #810).
  python.org's embeddable Python is signed, and the build fails unless every
  `.exe`, `.dll` and `.pyd` in it has a valid signature from an exact,
  expected signer, matched by certificate thumbprint and common name: the
  Python Software Foundation for everything except `vcruntime140.dll` and
  `vcruntime140_1.dll`, which are Microsoft's: their own signature ("Microsoft
  Windows Software Compatibility Publisher"), or the Windows system catalog's
  ("Microsoft Windows"), which Windows can report instead because it ships the
  same DLLs. Microsoft renews the catalog's certificate (a CI runner and a
  Windows 11 PC reported two different ones), so that one is matched by its
  exact name, the Windows System Component Verification usage and a chain to
  the pinned Microsoft Root Certificate Authority 2010. The SHA-256 pin on the
  archive fixes the files themselves. A failed check lists every file that did
  not match.
- **Hash-locked dependencies,** as the macOS DMG does: every dependency is an
  exact pin in `pyproject.toml` (with `pywin32`, mcp's Windows-only
  dependency, under a `sys_platform == 'win32'` marker), installed from
  `scripts/brain-lock-windows.txt` (`python3 scripts/dmg_brain.py lock`
  regenerates it with `uv pip compile --python-platform x86_64-pc-windows-msvc
  --generate-hashes`) with `--require-hashes --no-deps`, wheels only, from
  PyPI only, with `PIP_CONFIG_FILE` set to the null device and no `PIP_*`
  variable from the build machine. The build fails if the lock and the pins
  differ or if pip installed anything that is not an exact pin. The embeddable
  Python has no pip, so a host Python of the same minor version installs into
  its `Lib\site-packages` through a throwaway build venv, and the brain itself
  is built offline (`--no-build-isolation --no-index`) with the locked
  setuptools.
- **Only what the brain runs,** as the macOS DMG does (`PRUNE_SITE` in
  `scripts/dmg_brain.py`). setuptools is left out after the build: its
  unsigned launchers would ship, and its `distutils-precedence.pth` would run
  at every brain start. Of pywin32 only what mcp imports stays: `pywintypes`,
  `win32api`, `win32con` and `win32job` (with `_win32sysloader` and the
  pywintypes DLL). Pythonwin, COM, ISAPI, the service host, the demos, tests,
  headers and the other extension modules are left out. The build, and the
  install check on the installed copy, import these modules and fail if they
  do not load.
- **Still unsigned:** the two programs and the compiled parts of some dependency
  wheels (cffi, cryptography, msgpack, pillow, pydantic-core, pywin32,
  rpds-py, websockets). The build prints them; Smart App Control judges those
  by reputation.
- **Isolated brain:** `freefall-brain.cmd` runs `python.exe -I -B`, so user
  site-packages, `PYTHONPATH` and `PYTHONUSERBASE` cannot load code into it.
- **No build-machine paths:** the two programs are built with `--remap-path-prefix`
  for the checkout and the cargo home, pip installs with `--no-compile`,
  `direct_url.json` and the console-script launchers are removed, byte-code is
  compiled once with
  `python -B -m compileall -f -s <stage> -p brain\python --invalidation-mode unchecked-hash`,
  and the build fails if any staged file still names the checkout, the stage
  folder or the cargo home.

It builds a file; it does not sign, upload or publish. The `msi` CI job runs it
on every pull request, with Python 3.13 as the host.

```
pwsh clients/windows/packaging/build-msi.ps1 -HostPython python
```
