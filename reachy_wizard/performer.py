"""Plays one sentence at a time: its sound, its gesture, and the way back to rest."""

import hashlib
import logging
import threading
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
from reachy_mini.reachy_mini import INIT_ANTENNAS_JOINT_POSITIONS, INIT_HEAD_POSE
from reachy_mini.utils.interpolation import linear_pose_interpolation

log = logging.getLogger("reachy_wizard.performer")

TICK = 0.01
MAX_SPEED = 1.4
# The SDK rests the antennas 10 degrees out, because they shake when upright.
REST = (INIT_HEAD_POSE, np.array(INIT_ANTENNAS_JOINT_POSITIONS), 0.0)


class SoundError(Exception):
    """The robot's speaker could not play. The message is for the person using the app."""


class DaemonSound:
    """The robot's speaker, reached through the Reachy daemon."""

    def __init__(self, base_url: str, http: httpx.Client | None = None):
        self._http = http or httpx.Client(base_url=base_url, timeout=httpx.Timeout(15, connect=3))
        self._sent: set[str] = set()

    def play(self, path: Path) -> None:
        data = path.read_bytes()
        name = f"wizard-{hashlib.sha256(data).hexdigest()[:24]}.wav"
        try:
            if name in self._sent:
                reply = self._start(name)
                if reply.status_code != 404:
                    reply.raise_for_status()
                    return
                # The daemon restarted and lost its temporary files.
            self._http.post("/api/media/sounds/upload",
                            files={"file": (name, data, "audio/wav")}).raise_for_status()
            self._sent.add(name)
            self._start(name).raise_for_status()
        except httpx.HTTPError as e:
            log.warning("Could not play a sound: %s", e)
            raise SoundError("Can't play through Reachy's speaker. Is another app using it?") from e

    def _start(self, name: str) -> httpx.Response:
        return self._http.post("/api/media/play_sound", json={"file": name})

    def stop(self) -> None:
        self._quietly("/api/media/stop_sound")

    def set_sway(self, on: bool) -> None:
        self._quietly(f"/api/media/wobbling/{'enable' if on else 'disable'}")

    def _quietly(self, path: str) -> None:
        try:
            self._http.post(path, timeout=2).raise_for_status()
        except httpx.HTTPError as e:
            log.warning("The robot did not accept %s: %s", path, e)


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
        self._runs = 0
        self._listeners: list[Callable[[], None]] = []
        self.error: str | None = None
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
            except SoundError as e:
                error = str(e)
            except Exception:
                log.exception("Performance failed")
                error = "Lost contact with Reachy. Check that it's on and connected."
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
        try:
            if job.wav:
                self._sound.set_sway(True)
                self._sound.play(job.wav)
            started = time.monotonic()
            self._gesture(job, started, length)
            if length is not None and not job.cancelled.is_set():
                self._go_to_rest(job.cancelled)
                job.cancelled.wait(max(0.0, started + length - time.monotonic()))
        finally:
            if job.wav:
                # Also covers a Stop that arrived while the clip was uploading.
                if job.cancelled.is_set():
                    self._sound.stop()
                self._sound.set_sway(False)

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
        self._robot.set_target(head=head, antennas=antennas, body_yaw=body_yaw)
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
