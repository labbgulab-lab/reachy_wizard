"""Reachy's recorded movements, and choosing one that fits a sentence."""

import json
import logging
import os
import platform
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("reachy_wizard.gestures")

EMOTIONS = "pollen-robotics/reachy-mini-emotions-library"
DANCES = "pollen-robotics/reachy-mini-dances-library"
# A set somebody outside Pollen shares: dances made to well-known songs, each with its music. Reachy's own desktop app lists them among its dances too.
SONGS = "Anne-Charlotte/music"
# System cues in the emotions library that make no sense while speaking.
NOT_GESTURES = {"mini-deep-sleep", "sleep1", "switch-personality", "toc-toc-toc",
                "waiting", "wake-mini-up", "write-tag"}
LONG_SENTENCE = 120
# No movement but a place to be: Reachy says the sentence from hiding, head tucked down, and
# stays there until it is given something else to say or do. For peekaboo.
HIDE = "pose:hide"
POSES = [{"id": HIDE, "label": "Hide until the next sentence", "kind": "pose"}]


class Catalog:
    def __init__(self, emotions: Any, dances: Any, songs: Any = None, own: Any = None):
        self._libraries = {"emotion": emotions, "dance": dances, "song": songs or _NoMoves(),
                           "own": own or _NoMoves()}
        self._ids = {
            f"{kind}:{name}": (kind, name)
            for kind, library in self._libraries.items()
            for name in sorted(library.list_moves())
            if name not in NOT_GESTURES
        }

    @classmethod
    def load(cls) -> "Catalog":
        from reachy_mini.motion.recorded_move import RecordedMoves

        try:
            songs: Any = RecordedMoves(SONGS)
        except Exception:
            # They are an extra from somebody else's page, which may be gone or out of reach.
            log.warning("The dances with music could not be loaded. The rest works.")
            songs = _NoMoves()
        return cls(RecordedMoves(EMOTIONS), RecordedMoves(DANCES), songs, OwnMoves(own_folder()))

    @classmethod
    def empty(cls) -> "Catalog":
        return cls(_NoMoves(), _NoMoves())

    def names(self) -> list[dict[str, str]]:
        return [{"id": i, "label": self._name(i), "kind": kind}
                for i, (kind, _) in self._ids.items()]

    def _name(self, gesture_id: str) -> str:
        kind, name = self._ids[gesture_id]
        given = getattr(self._libraries[kind], "name", lambda _: None)(name)
        return given or _label(name)

    def get(self, gesture_id: str) -> Any | None:
        if gesture_id not in self._ids:
            return None
        kind, name = self._ids[gesture_id]
        return self._libraries[kind].get(name)

    def whole_dances(self) -> list[tuple[str, str, float]]:
        """The dances with music and our own: id, name, and how many seconds each lasts."""
        return [(i, self._name(i), float(self.get(i).duration))
                for i, (kind, _) in self._ids.items() if kind in ("own", "song")]

    def sound(self, gesture_id: str) -> Path | None:
        """The movement's own sound, which only some have."""
        move = self.get(gesture_id)
        return getattr(move, "sound_path", None) if move else None

    def menu(self) -> str:
        """The choices as shown to the model: id and the start of its description."""
        # Without the dances with music, which are shows of their own and not body language.
        return "\n".join(f"{i}: {(self.get(i).description or '')[:90]}"
                         for i, (kind, _) in self._ids.items() if kind in ("emotion", "dance"))


def own_folder() -> Path:
    """Where Marionette, Reachy's app for recording a movement by hand, keeps what it records."""
    if os.environ.get("REACHY_WIZARD_DANCES"):
        return Path(os.environ["REACHY_WIZARD_DANCES"])
    system = platform.system().lower()
    if "windows" in system:
        return Path.home() / "Documents" / "ReachyMini" / "datasets"
    if "darwin" in system:
        return Path.home() / "Library" / "Application Support" / "ReachyMini" / "datasets"
    return Path.home() / "reachy_mini_datasets"


class OwnMoves:
    """Dances recorded on this robot with Marionette: a movement file, and a sound file beside it.

    They are read when the app starts, so a new recording shows after the app is started again.
    """

    SOUNDS = (".wav", ".mp3", ".ogg", ".oga", ".opus", ".flac", ".m4a", ".aac")

    def __init__(self, folder: Path):
        self._files: dict[str, Path] = {}
        for path in sorted(folder.glob("*/data/*.json")) if folder.is_dir() else []:
            if not self._moves(path):
                continue
            name = path.stem if path.stem not in self._files else f"{path.parts[-3]} {path.stem}"
            self._files[name] = path

    @staticmethod
    def _moves(path: Path) -> bool:
        # Marionette also keeps sound it recorded on its own, as a movement file with no movement.
        try:
            return len(json.loads(path.read_text(encoding="utf-8"))["set_target_data"]) > 1
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def list_moves(self) -> list[str]:
        return list(self._files)

    def name(self, name: str) -> str | None:
        """What to call the dance: the first line of a text file beside it, if there is one.

        Marionette's own names are for file names. A dance to a Hebrew song wants its real name.
        """
        try:
            lines = self._files[name].with_suffix(".txt").read_text(encoding="utf-8-sig").split("\n")
        except (OSError, ValueError):
            return None
        return lines[0].strip()[:60] or None

    def get(self, name: str) -> Any:
        from reachy_mini.motion.recorded_move import RecordedMove

        path = self._files[name]
        sound = next((s for e in self.SOUNDS if (s := path.with_suffix(e)).exists()), None)
        return RecordedMove(json.loads(path.read_text(encoding="utf-8")), sound)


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
