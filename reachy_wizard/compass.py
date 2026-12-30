"""Where a voice comes from, as Reachy's microphones hear it.

The microphones sit in Reachy's head, so the direction is told from where the head points.
The robot's own software works it out, and this app asks over the robot's local web API.
"""

import math
import time

import httpx

from .loudness import ROBOT


class Compass:
    def __init__(self, http: httpx.Client | None = None):
        self._http = http or httpx.Client(base_url=ROBOT, timeout=1)

    def works(self, tries: int = 8, wait: float = 0.25) -> bool:
        """Whether this robot can tell directions at all.

        Reachy software from 1.16 starts working directions out only when first asked, and
        answers nothing until its first reading is in. So one empty answer is not yet a no.
        """
        for attempt in range(tries):
            if self._ask() is not None:
                return True
            if attempt + 1 < tries:
                time.sleep(wait)
        return False

    def voice(self) -> float | None:
        """How many degrees to the left of the head a voice is, right being negative.

        None when no voice is heard just now. A voice from behind sounds like one from the front.
        """
        heard = self._ask()
        if not heard or not heard.get("speech_detected"):
            return None
        try:
            # The robot counts from its left (0) over the front (a quarter turn) to its right.
            return 90.0 - math.degrees(float(heard["angle"]))
        except (KeyError, TypeError, ValueError):
            return None

    def _ask(self) -> dict | None:
        try:
            reply = self._http.get("/api/state/doa")
            heard = reply.json() if reply.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None
        return heard if isinstance(heard, dict) else None

    def close(self) -> None:
        self._http.close()
