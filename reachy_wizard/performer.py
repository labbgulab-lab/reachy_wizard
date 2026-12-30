"""Plays one sentence at a time: its sound, its gesture, and the way back to rest."""

import logging
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from reachy_mini.io.protocol import SetSpeechOffsetsCmd
from reachy_mini.reachy_mini import (
    INIT_ANTENNAS_JOINT_POSITIONS,
    INIT_HEAD_POSE,
    SLEEP_ANTENNAS_JOINT_POSITIONS,
    SLEEP_HEAD_POSE,
)
from reachy_mini.utils.interpolation import linear_pose_interpolation
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("reachy_wizard.performer")

TICK = 0.01
MAX_SPEED = 1.4
# How high the loudest moment of a recording is raised, where 1 is the most the speaker takes.
LOUDEST = 0.95
# For about a second after the line closes, the SDK raises the second one.
GONE = (ConnectionError, ConnectionClosed)
LOST = "Lost contact with Reachy. Check that it's on, then start this app again."
# The SDK rests the antennas 10 degrees out, because they shake when upright.
REST = (INIT_HEAD_POSE, np.array(INIT_ANTENNAS_JOINT_POSITIONS), 0.0)


class SoundError(Exception):
    """The robot's speaker could not play. The message is for the person using the app."""


class RobotSound:
    """The robot's speaker, kept open so that speech starts the moment it is asked for.

    The SDK's play_sound looks for the speaker again every time, which takes seconds on a
    computer. Pushing into a speaker that is already open takes about a tenth of a second.
    """

    def __init__(self, robot: Any):
        self._robot, self._media = robot, robot.media
        self._lock = threading.Lock()
        # Counts what was started and stopped, so that music still being read knows it is over.
        self._turn = 0
        if self._media.audio is not None:
            # In this order: the SDK starts the sway together with the speaker.
            robot.enable_wobbling()
            self._media.enable_wobbling(self._sway)
            self._media.start_playing()

    def _sway(self, offsets: tuple[float, ...]) -> None:
        # Replaces the SDK's own version, which can fail on a closed line and block Stop.
        try:
            self._robot.client.send_command(SetSpeechOffsetsCmd(offsets=list(offsets)))
        except GONE:
            pass

    def play(self, path: Path, music: bool = False) -> float:
        """Starts the sound and returns how many seconds it lasts.

        A voice is a mono 16-bit WAV file. Music may be any usual kind of sound file.
        """
        if self._media.audio is None:
            raise SoundError("Can't play through Reachy's speaker. Is another app using it?")
        rate = self._media.get_output_audio_samplerate()
        if music or path.suffix.lower() != ".wav":
            return self._play_music(path, rate)
        samples = _samples(path, rate)
        with self._lock:
            self._turn += 1
            self._media.push_audio_sample(samples)
        return len(samples) / rate

    def _play_music(self, path: Path, rate: int) -> float:
        # Music lasts minutes and takes seconds to read, so it starts while it is being read.
        song = _Song(path, rate)
        with self._lock:
            self._turn += 1
            mine = self._turn
        threading.Thread(target=self._feed, args=(song, mine, rate), name="music",
                         daemon=True).start()
        return song.seconds

    def _feed(self, song: "_Song", mine: int, rate: int) -> None:
        try:
            for part in song.parts(rate // 2):
                with self._lock:
                    if self._turn != mine:
                        return
                    self._media.push_audio_sample(part)
        except Exception:
            log.exception("The music stopped early")
        finally:
            song.close()

    def stop(self) -> None:
        with self._lock:
            self._turn += 1
            if self._media.audio is not None:
                self._media.audio.clear_player()

    def close(self) -> None:
        if self._media.audio is None:
            return
        try:
            self._robot.disable_wobbling()
        except GONE:
            log.info("Reachy was already gone")
        self._media.stop_playing()


@dataclass
class _Job:
    text: str
    wav: Path | None
    gestures: list[str]
    sentence_id: str | None
    # A dance on its own: at its own pace, with its own sound for as long as that lasts.
    dance: bool = False
    cancelled: threading.Event = field(default_factory=threading.Event)


class Performer:
    def __init__(self, robot: Any, sound: Any, catalog: Any, settle: float = 0.5,
                 blend: float = 0.3):
        self._robot, self._sound, self._catalog = robot, sound, catalog
        self._settle_time, self._blend_time = settle, blend
        self._pose = REST
        # Where Reachy waits between sentences, how long it takes to get there, and the place
        # it last finished going to.
        self._wait_at, self._ease, self._settled = REST, settle, REST
        self._changed = threading.Condition()
        self._next: _Job | None = None
        self._current: _Job | None = None
        self._now: dict[str, Any] | None = None
        self._closed = False
        self._lost = False
        self._runs = 0
        self._listeners: list[Callable[[], None]] = []
        self.error: str | None = None
        self.failures = 0
        self._thread = threading.Thread(target=self._work, name="performer", daemon=True)
        self._thread.start()

    def perform(self, text: str, wav: Path | None, gestures: list[str],
                sentence_id: str | None = None, dance: bool = False) -> None:
        """Start this now, replacing whatever is playing. Returns straight away.

        A sentence sets the pace of its movement. With `dance`, the movement keeps its own
        pace and `wav` is its music, in any format the speaker's software reads.
        """
        with self._changed:
            if self._current:
                self._current.cancelled.set()
            self._next = _Job(text, wav, gestures, sentence_id, dance)
            self._changed.notify_all()

    def lean(self, pose: tuple[Any, Any, float] | None = None, seconds: float = 0.9) -> None:
        """Wait in this pose between sentences, for example leaning in to listen.

        It is no sentence: nothing is interrupted, and Reachy does not count as busy. Without a
        pose, Reachy goes back to its usual rest.
        """
        with self._changed:
            self._wait_at = REST if pose is None else pose
            self._ease = self._settle_time if pose is None else seconds
            self._changed.notify_all()

    def stop(self) -> None:
        with self._changed:
            self._next = None
            if self._current:
                self._current.cancelled.set()
        self._sound.stop()

    def close(self) -> None:
        self.stop()
        with self._changed:
            self._wait_at = REST
            self._closed = True
            self._changed.notify_all()
        self._thread.join(timeout=self._settle_time + 3)

    def now(self) -> dict[str, Any] | None:
        return self._now

    def busy(self) -> bool:
        with self._changed:
            return self._current is not None or self._next is not None

    def on_change(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    # The worker thread

    def _work(self) -> None:
        while True:
            with self._changed:
                self._current = None
                self._changed.wait_for(lambda: self._next or self._closed
                                       or self._settled is not self._wait_at)
                if self._next is None and self._closed:
                    return
                job, self._next = self._next, None
                self._current = job
            if job is None:
                # Only the place to wait has changed.
                try:
                    self._go_to_rest()
                except Exception:
                    log.exception("Could not change pose")
                    self._settled = self._wait_at
                continue
            error = None
            try:
                self._play(job)
                if self._lost:
                    error = LOST
            except SoundError as e:
                error = str(e)
            except Exception:
                log.exception("Performance failed")
                error = "Something went wrong while moving Reachy. Try again."
            if error:
                self.failures += 1
            self.error = error
            self._announce(None)
            if self._next is None:
                try:
                    self._go_to_rest()
                except Exception:
                    log.exception("Could not return to rest")

    def _play(self, job: _Job) -> None:
        self.error = None
        if job.dance:
            length = None
            shown = sum(m.duration for m in map(self._catalog.get, job.gestures) if m) or None
        else:
            shown = length = _seconds(job.wav) if job.wav else None
        self._runs += 1
        self._announce({"text": job.text, "id": job.sentence_id, "seconds": shown,
                        "run": self._runs})
        finished = False
        try:
            if job.wav and job.dance:
                music = self._sound.play(job.wav, music=True)
            else:
                music = self._sound.play(job.wav) if job.wav else None
            started = time.monotonic()
            self._gesture(job, started, length)
            if job.dance:
                # Music that outlasts its dance is heard to the end.
                job.cancelled.wait(max(0.0, started + (music or 0.0) - time.monotonic()))
            elif length is not None and not job.cancelled.is_set():
                self._go_to_rest(job.cancelled)
                job.cancelled.wait(max(0.0, started + length - time.monotonic()))
            finished = not job.cancelled.is_set()
        finally:
            # Also covers a Stop that arrived while the sound was starting.
            if job.wav and not finished:
                self._sound.stop()

    def _gesture(self, job: _Job, started: float, length: float | None) -> None:
        moves = [m for m in (self._catalog.get(g) for g in job.gestures) if m]
        for i, move in enumerate(moves):
            if length is None:
                speed, limit = 1.0, move.duration
            else:
                share = length / len(moves)
                speed = min(MAX_SPEED, max(1.0, move.duration / share))
                limit = min(move.duration / speed, started + share * (i + 1) - time.monotonic())
            begin, origin = time.monotonic(), self._pose
            while (elapsed := time.monotonic() - begin) < limit:
                target = move.evaluate(min(elapsed * speed, move.duration - 0.01))
                self._send(_mix(origin, target, min(1.0, elapsed / self._blend_time)))
                if job.cancelled.wait(TICK):
                    return

    def _go_to_rest(self, cancelled: threading.Event | None = None) -> None:
        begin, origin, target = time.monotonic(), self._pose, self._wait_at
        seconds = self._settle_time if target is REST else self._ease
        if not _same(origin, target):
            while (elapsed := time.monotonic() - begin) < seconds:
                part = elapsed / seconds
                self._send(_mix(origin, target, part * part * (3 - 2 * part)))
                if cancelled.wait(TICK) if cancelled else (
                        time.sleep(TICK) or self._next or self._wait_at is not target):
                    return
            self._send(target)
        # Also when contact was lost on the way, so that it is tried once and not for ever.
        self._settled = target

    def _send(self, pose: tuple[Any, Any, float]) -> None:
        head, antennas, body_yaw = pose
        try:
            self._robot.set_target(head=head, antennas=antennas, body_yaw=body_yaw)
        except GONE:
            # The SDK reports a loss after one quiet second. Speech goes on meanwhile.
            self._lost = True
            return
        self._lost = False
        self._pose = pose

    def _announce(self, now: dict[str, Any] | None) -> None:
        self._now = now
        for listener in self._listeners:
            try:
                listener()
            except Exception:
                log.exception("A listener failed")


def _mix(a: tuple[Any, Any, float], b: tuple[Any, Any, float], part: float
         ) -> tuple[Any, Any, float]:
    if part >= 1:
        return np.asarray(b[0]), np.asarray(b[1], dtype=float), float(b[2])
    return (linear_pose_interpolation(np.asarray(a[0]), np.asarray(b[0]), part),
            (1 - part) * np.asarray(a[1]) + part * np.asarray(b[1]),
            float((1 - part) * a[2] + part * b[2]))


def _same(a: tuple[Any, Any, float], b: tuple[Any, Any, float]) -> bool:
    return all(np.allclose(x, y) for x, y in zip(a, b))


def _seconds(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def _samples(path: Path, rate: int) -> Any:
    """A mono 16-bit WAV as samples between -1 and 1, at the speaker's own rate."""
    with wave.open(str(path)) as w:
        sound, had = np.frombuffer(w.readframes(w.getnframes()), "<i2") / 32768, w.getframerate()
    # Voice services leave room above the loudest moment. Reachy's small speaker needs all of it.
    peak = float(np.abs(sound).max()) if len(sound) else 0.0
    if 0 < peak < LOUDEST:
        sound = sound * (LOUDEST / peak)
    count = round(len(sound) * rate / had)
    if count == len(sound):
        return sound.astype(np.float32)
    # Dropping the frequencies the new rate can't hold keeps them from folding back as noise.
    return (np.fft.irfft(np.fft.rfft(sound), count) * (count / len(sound))).astype(np.float32)



class _Song:
    """A sound file of any usual kind, read bit by bit as mono samples at the speaker's rate.

    It is read through GStreamer, which the SDK brings and plays its own sounds with.
    """

    UNREADABLE = "Reachy can't read this dance's music."

    def __init__(self, path: Path, rate: int):
        try:
            import gi

            gi.require_version("Gst", "1.0")
            from gi.repository import Gst

            Gst.init(None)
            self._gst = Gst
            self._line = Gst.parse_launch(
                "filesrc name=file ! decodebin ! audioconvert ! audioresample ! "
                f"audio/x-raw,format=F32LE,channels=1,rate={rate} ! appsink name=out sync=false")
        except Exception as e:
            log.warning("Music can't be read here: %s", e)
            raise SoundError(self.UNREADABLE) from e
        self._line.get_by_name("file").set_property("location", str(path))
        self._out = self._line.get_by_name("out")
        self._line.set_state(Gst.State.PAUSED)
        # Paused is reached once the first sound has been read, so a broken file shows here.
        if self._line.get_state(5 * Gst.SECOND)[0] != Gst.StateChangeReturn.SUCCESS:
            self.close()
            raise SoundError(self.UNREADABLE)
        known, length = self._line.query_duration(Gst.Format.TIME)
        self.seconds = length / Gst.SECOND if known and length > 0 else 0.0

    def parts(self, at_least: int) -> Any:
        """The samples in order, in pieces of at least this many."""
        self._line.set_state(self._gst.State.PLAYING)
        held: list[Any] = []
        count = 0
        # Nothing for five seconds means the end.
        while (sample := self._out.emit("try-pull-sample", 5 * self._gst.SECOND)) is not None:
            buffer = sample.get_buffer()
            held.append(np.frombuffer(buffer.extract_dup(0, buffer.get_size()), np.float32))
            count += len(held[-1])
            if count >= at_least:
                yield np.concatenate(held)
                held, count = [], 0
        if held:
            yield np.concatenate(held)

    def close(self) -> None:
        self._line.set_state(self._gst.State.NULL)


# Hiding: most of the way down to where Reachy sleeps, head tucked and antennas folded.
HIDING = _mix(REST, (SLEEP_HEAD_POSE, SLEEP_ANTENNAS_JOINT_POSITIONS, 0.0), 0.85)
# How long going into hiding takes.
DUCK = 0.7
