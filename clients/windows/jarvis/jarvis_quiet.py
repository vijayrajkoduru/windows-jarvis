"""The PC's sound waits while the user talks to JARVIS.

`hold` pauses every player that plays (a YouTube video in the browser,
Spotify, Media Player) through Windows' own media control, and mutes what is
still heard after that (a program without such a control). `release` plays
them again from where they were. JARVIS's own voice and Windows' own sounds
are left alone.

It needs the packages in README.md ("The sound waits") in the listener's
Python; without them nothing is paused and the rest of JARVIS works as before.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("jarvis")
LOOK_S = 0.2  # how often it looks for sound that is still heard
LOOKS = 8  # so many times; what starts after that was started by the user
HEARD = 0.001  # peak of a program's sound (0 to 1) that counts as heard
OURS = ("freefall",)  # the app reads its answers aloud


class Windows:
    """The players and the programs' sound. Use it in one thread."""

    def __init__(self):
        import comtypes

        try:  # the player's answers are waited for, which only this kind of thread may
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        except OSError:  # the import itself had made it the other kind
            comtypes.CoUninitialize()
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        from pycaw.api.endpointvolume import IAudioMeterInformation
        from pycaw.utils import AudioUtilities
        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus,
        )

        self.meter, self.audio = IAudioMeterInformation, AudioUtilities
        self.status = GlobalSystemMediaTransportControlsSessionPlaybackStatus
        self.manager = GlobalSystemMediaTransportControlsSessionManager.request_async().get()

    def playing(self) -> list:
        return [p for p in self.manager.get_sessions() if self.plays(p)]

    def plays(self, player) -> bool:
        return player.get_playback_info().playback_status == self.status.PLAYING

    def pause(self, player) -> bool:
        return bool(player.try_pause_async().get())

    def play(self, player) -> bool:
        return bool(player.try_play_async().get())

    def programs(self) -> list[tuple[str, object]]:
        """(lasting name, sound) of each program but JARVIS and Windows itself."""
        found = []
        for s in self.audio.GetAllSessions():
            pid = s.ProcessId
            if pid in (0, os.getpid()) or s.State == 2:  # 2: gone
                continue
            if s.Process is not None and s.Process.name().lower().startswith(OURS):
                continue
            found.append((s.Identifier, s))
        return found

    def heard(self, program) -> bool:
        return program._ctl.QueryInterface(self.meter).GetPeakValue() > HEARD

    def muted(self, program) -> bool:
        return bool(program.SimpleAudioVolume.GetMute())

    def mute(self, program, on: bool) -> None:
        program.SimpleAudioVolume.SetMute(int(on), None)


class Quiet:
    """Holds the sound in its own thread, so nobody waits for it. Every hold
    has an end: the sound comes back even when nobody asks for it."""

    def __init__(self, note: Path, windows=Windows):
        self.note = note  # what is muted: Windows keeps a mute even after a power cut
        self.make = windows
        self.until = 0.0  # held until then
        self.play_again = True
        self.paused = False  # players are waiting
        self.ready = False
        self.change = threading.Condition()

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def hold(self, seconds: float) -> None:
        """From now, for at most `seconds` more."""
        with self.change:
            self.until = time.monotonic() + seconds
            self.play_again = True
            self.change.notify()

    def release(self, play: bool = True) -> None:
        """`play` False: what was paused stays paused (the user wants that)."""
        with self.change:
            if self.until:
                self.until, self.play_again = 0.0, play
                self.change.notify()

    @property
    def held(self) -> bool:
        return time.monotonic() < self.until

    def _run(self) -> None:
        try:
            windows = self.make()
        except Exception as exc:
            log.info("the sound is not paused for you (%s)", type(exc).__name__)
            return
        self.ready = True
        self._unmute(windows)  # left over from a power cut
        while True:
            with self.change:
                while not self.held:
                    self.change.wait()
            self._once(windows)

    def _once(self, windows) -> None:
        """One hold, from the pause to the sound coming back."""
        players, mine = [], []
        for player in self._try(windows.playing) or []:
            if self._try(windows.pause, player):
                players.append(player)
                self.paused = True
        looks = 0
        while self.held:
            self._wait(LOOK_S)  # a paused player needs a moment to fall silent
            looks += 1
            for name, program in (self._try(windows.programs) or []) if self.held and looks <= LOOKS else []:
                if self._try(windows.heard, program) and self._try(windows.muted, program) is False:
                    mine.append((name, program))
                    self._write(sorted({n for n, _ in mine}))
                    self._try(windows.mute, program, True)
        for _, program in mine:
            self._try(windows.mute, program, False)
        if mine:
            self._unmute(windows)
        for player in players if self.play_again else []:
            if self._try(windows.plays, player) is False:
                self._try(windows.play, player)
        self.paused = False
        if players or mine:
            again = "plays again" if self.play_again else "stays paused"
            log.info("the sound %s (%d paused, %d muted)", again, len(players), len(mine))

    def _wait(self, seconds: float) -> None:
        with self.change:
            if self.held:
                left = max(0.0, self.until - time.monotonic())
                self.change.wait(min(seconds, left))

    def _unmute(self, windows) -> None:
        """Every program in the note gets its sound back, then the note goes."""
        try:
            names = json.loads(self.note.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        there = [(n, program) for n, program in self._try(windows.programs) or [] if n in names]
        for _, program in there:
            self._try(windows.mute, program, False)
        self._write([n for n in names if n not in {name for name, _ in there}])

    def _write(self, names: list[str]) -> None:
        try:
            if names:
                self.note.write_text(json.dumps(names), encoding="utf-8")
            else:
                self.note.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("what is muted is not written down (%s)", type(exc).__name__)

    @staticmethod
    def _try(do, *args):
        """None when it failed: a player or a program can go at any moment."""
        try:
            return do(*args)
        except Exception as exc:
            log.info("%s: %s", do.__name__, type(exc).__name__)
            return None
