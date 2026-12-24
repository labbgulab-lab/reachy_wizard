"""Reachy's recorded movements, and choosing one that fits a sentence."""

import json
import logging
import re
from collections.abc import Callable
from typing import Any

import httpx

log = logging.getLogger("reachy_wizard.gestures")

EMOTIONS = "pollen-robotics/reachy-mini-emotions-library"
DANCES = "pollen-robotics/reachy-mini-dances-library"
# System cues in the emotions library that make no sense while speaking.
NOT_GESTURES = {"mini-deep-sleep", "sleep1", "switch-personality", "toc-toc-toc",
                "waiting", "wake-mini-up", "write-tag"}
LONG_SENTENCE = 120


class Catalog:
    def __init__(self, emotions: Any, dances: Any):
        self._libraries = {"emotion": emotions, "dance": dances}
        self._ids = {
            f"{kind}:{name}": (kind, name)
            for kind, library in self._libraries.items()
            for name in sorted(library.list_moves())
            if name not in NOT_GESTURES
        }

    @classmethod
    def load(cls) -> "Catalog":
        from reachy_mini.motion.recorded_move import RecordedMoves

        return cls(RecordedMoves(EMOTIONS), RecordedMoves(DANCES))

    @classmethod
    def empty(cls) -> "Catalog":
        return cls(_NoMoves(), _NoMoves())

    def names(self) -> list[dict[str, str]]:
        return [{"id": i, "label": _label(name), "kind": kind}
                for i, (kind, name) in self._ids.items()]

    def get(self, gesture_id: str) -> Any | None:
        if gesture_id not in self._ids:
            return None
        kind, name = self._ids[gesture_id]
        return self._libraries[kind].get(name)

    def menu(self) -> str:
        """The choices as shown to the model: id and the start of its description."""
        return "\n".join(f"{i}: {(self.get(i).description or '')[:90]}" for i in self._ids)


class _NoMoves:
    def list_moves(self) -> list[str]:
        return []


def _label(name: str) -> str:
    words = re.sub(r"(\d+)$", r" \1", name).replace("_", " ").replace("-", " ")
    return " ".join(words.split()).capitalize()


class GesturePicker:
    model = "gemini-3.5-flash-lite"

    def __init__(self, key: str | Callable[[], str | None] | None, catalog: Catalog, http: httpx.Client | None = None):
        self._key = key
        self._catalog = catalog
        self._http = http or httpx.Client(timeout=4)
        self._instructions = (
            "You choose body language for Reachy, a small expressive robot, while it says a "
            "sentence aloud, usually in Hebrew. Choose the movement a warm, lively speaker "
            "would make. Choose a dance only for playful or celebratory sentences. Answer "
            "with a JSON list of ids from this list and nothing else: one id, or two in "
            "speaking order if the sentence is long and its mood changes.\n\n" + catalog.menu()
        )

    def pick(self, text: str) -> list[str]:
        """Up to two gesture ids. Empty when anything goes wrong, so speech never waits on it."""
        key = self._key() if callable(self._key) else self._key
        if not key:
            return []
        try:
            reply = self._http.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                headers={"x-goog-api-key": key},
                json={
                    "systemInstruction": {"parts": [{"text": self._instructions}]},
                    "contents": [{"role": "user", "parts": [{"text": text}]}],
                },
            )
            reply.raise_for_status()
            answer = reply.json()["candidates"][0]["content"]["parts"][0]["text"]
            found = re.search(r"\[.*\]", answer, re.S)
            choices = json.loads(found.group()) if found else []
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as e:
            log.warning("No gesture chosen (%s)", type(e).__name__)
            return []
        known = [c for c in choices if isinstance(c, str) and self._catalog.get(c)]
        return known[:2 if len(text) > LONG_SENTENCE else 1]
