"""The personalities Reachy can take in a conversation, kept in one JSON file."""

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .store import MAX_NAME, MAX_TEXT, StoreError

log = logging.getLogger("reachy_wizard.personalities")

MAX_INSTRUCTIONS = 8000


@dataclass
class Personality:
    id: str
    name: str
    # Who Reachy is and what it should do, as told to the language model.
    instructions: str
    # Said word for word when the conversation starts. Empty lets the model open.
    opening: str = ""
    # The movement that goes with the opening. Empty has one chosen to fit the words.
    movement: str = ""


def _clean(name: str, instructions: str, opening: str, movement: str = "") -> dict[str, str]:
    name, instructions, opening = " ".join(name.split()), instructions.strip(), opening.strip()
    if not name:
        raise StoreError("Give the personality a name.")
    if len(name) > MAX_NAME:
        raise StoreError(f"Keep the name under {MAX_NAME} characters.")
    if not instructions:
        raise StoreError("Write what Reachy should be like first.")
    if len(instructions) > MAX_INSTRUCTIONS:
        raise StoreError(f"Keep the instructions under {MAX_INSTRUCTIONS} characters.")
    if len(opening) > MAX_TEXT:
        raise StoreError(f"Keep the opening sentence under {MAX_TEXT} characters.")
    return {"name": name, "instructions": instructions, "opening": opening,
            "movement": movement.strip()}


class Personalities:
    def __init__(self, home: Path):
        self.path = Path(home) / "personalities.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._all = self._load()

    def all(self) -> list[Personality]:
        with self._lock:
            return list(self._all)

    def get(self, personality_id: str) -> Personality:
        with self._lock:
            for personality in self._all:
                if personality.id == personality_id:
                    return personality
        raise StoreError("That personality no longer exists.")

    def add(self, name: str, instructions: str, opening: str = "",
            movement: str = "") -> Personality:
        new = Personality(uuid.uuid4().hex[:12], **_clean(name, instructions, opening, movement))
        with self._lock:
            self._save(self._all + [new])
        return new

    def update(self, personality_id: str, **changes: str) -> Personality:
        with self._lock:
            old = self.get(personality_id)
            fields = {"name": old.name, "instructions": old.instructions, "opening": old.opening,
                      "movement": old.movement}
            new = Personality(old.id, **_clean(**(fields | changes)))
            self._save([new if p.id == old.id else p for p in self._all])
        return new

    def delete(self, personality_id: str) -> None:
        with self._lock:
            self.get(personality_id)
            self._save([p for p in self._all if p.id != personality_id])

    # Inside

    def _load(self) -> list[Personality]:
        if not self.path.exists():
            return []
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
            return [Personality(**p) for p in data["personalities"]]
        except (ValueError, KeyError, TypeError):
            aside = self.path.with_name(f"personalities.damaged-{time.time_ns()}.json")
            os.replace(self.path, aside)
            log.error("Could not read the personalities file. Kept it as %s", aside.name)
            return []

    def _save(self, personalities: list[Personality]) -> None:
        temporary = self.path.with_suffix(".tmp")
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "personalities": [asdict(p) for p in personalities]}, f,
                      ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, self.path)
        self._all = personalities
