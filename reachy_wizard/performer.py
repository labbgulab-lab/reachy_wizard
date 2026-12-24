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
from reachy_mini.reachy_mini import INIT_ANTENNAS_JOINT_POSITIONS, INIT_HEAD_POSE
from reachy_mini.utils.interpolation import linear_pose_interpolation
from websockets.exceptions import ConnectionClosed

log = logging.getLogger("reachy_wizard.performer")

TICK = 0.01
MAX_SPEED = 1.4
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

    def play(self, path: Path) -> None:
        if self._media.audio is None:
            raise SoundError("Can't play through Reachy's speaker. Is another app using it?")
        samples = _samples(path, self._media.get_output_audio_samplerate())
        with self._lock:
            self._media.push_audio_sample(samples)

    def stop(self) -> None:
        if self._media.audio is not None:
            with self._lock:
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
    cancelled: threading.Event = field(default_factory=threading.Event)


class Performer:
    def __init__(self, robot: Any, sound: Any, catalog: Any, settle: float = 0.5,
                 blend: float = 0.3):
        self._robot, self._sound, self._catalog = robot, sound, catalog
        self._settle_time, self._blend_time = settle, blend
        self._pose = REST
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
                sentence_id: str | None = None) -> None:
        """Start this now, replacing whatever is playing. Returns straight away."""
        with self._changed:
            if self._current:
                self._current.cancelled.set()
            self._next = _Job(text, wav, gestures, sentence_id)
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
                self._changed.wait_for(lambda: self._next or self._closed)
                if self._next is None:
                    return
                job, self._next = self._next, None
                self._current = job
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
        length = _seconds(job.wav) if job.wav else None
        self._runs += 1
        self._announce({"text": job.text, "id": job.sentence_id, "seconds": length,
                        "run": self._runs})
        finished = False
        try:
            if job.wav:
                self._sound.play(job.wav)
            started = time.monotonic()
            self._gesture(job, started, length)
            if length is not None and not job.cancelled.is_set():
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
        begin, origin = time.monotonic(), self._pose
        if _same(origin, REST):
            return
        while (elapsed := time.monotonic() - begin) < self._settle_time:
            part = elapsed / self._settle_time
            self._send(_mix(origin, REST, part * part * (3 - 2 * part)))
            if cancelled.wait(TICK) if cancelled else (time.sleep(TICK) or self._next):
                return
        self._send(REST)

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
    count = round(len(sound) * rate / had)
    if count == len(sound):
        return sound.astype(np.float32)
    # Dropping the frequencies the new rate can't hold keeps them from folding back as noise.
    return (np.fft.irfft(np.fft.rfft(sound), count) * (count / len(sound))).astype(np.float32)
