"""How loud Reachy's speaker is set.

The volume belongs to the robot's own software, which this app asks over the robot's local
web API. A robot can come back from a restart quieter than it was left, so a volume chosen
in this app is kept and set again each time the app starts.
"""

import logging
import threading
import time
from collections.abc import Callable

import httpx

log = logging.getLogger("reachy_wizard.loudness")

# Reachy's own software, on the machine this app runs on.
ROBOT = "http://127.0.0.1:8000"
# Somebody may change the volume from Reachy's own dashboard, so it is asked again now and then.
FRESH = 5.0


class LoudnessError(Exception):
    """The volume could not be changed. The message is for the person using the app."""


class Speaker:
    def __init__(self, http: httpx.Client | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self._http = http or httpx.Client(base_url=ROBOT, timeout=2)
        self._clock = clock
        self._lock = threading.Lock()
        self._volume: int | None = None
        self._asked: float | None = None

    def volume(self) -> int | None:
        """From 0 to 100, or None when the robot's software does not say."""
        with self._lock:
            now = self._clock()
            if self._asked is None or now - self._asked >= FRESH:
                self._asked = now
                try:
                    reply = self._http.get("/api/volume/current")
                    reply.raise_for_status()
                    self._volume = int(reply.json()["volume"])
                except (httpx.HTTPError, ValueError, KeyError, TypeError):
                    self._volume = None
            return self._volume

    def set(self, volume: int) -> int:
        volume = max(0, min(100, int(volume)))
        with self._lock:
            try:
                reply = self._http.post("/api/volume/set", json={"volume": volume})
                reply.raise_for_status()
            except httpx.HTTPError as e:
                log.warning("The volume could not be set: %s", e)
                raise LoudnessError("Reachy's volume could not be changed. Try again.") from e
            self._volume, self._asked = volume, self._clock()
            return volume

    def restore(self, volume: object) -> None:
        """Sets the volume chosen last time, if one was chosen. Never stops the app starting."""
        if not isinstance(volume, int) or isinstance(volume, bool):
            return
        try:
            self.set(volume)
        except LoudnessError:
            pass

    def close(self) -> None:
        self._http.close()
