"""Shows: sentences, dances and pauses that Reachy plays one after another at one press."""

import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable

from .gestures import HIDE
from .store import MAX_NAME, StoreError, clean_text
from .voices import VoiceError

log = logging.getLogger("reachy_wizard.shows")

MAX_STEPS = 40
MAX_PAUSE = 30.0
# A breath between one step and the next.
GAP = 0.4
BAD_STEP = "Each step of a show is a sentence, a dance or a pause."


@dataclass
class Show:
    id: str
    name: str
    # In order. Each is {"say": words, "gestures": [ids]}, {"dance": id} or {"pause": seconds}.
    # A sentence without "gestures" has its movement chosen to fit the words. One with
    # "hide": true is said from hiding, where Reachy stays until the next sentence or dance.
    steps: list[dict[str, Any]]


def _clean(name: Any, steps: Any, movements: set[str], dances: set[str]) -> dict[str, Any]:
    name = " ".join(str(name).split())
    if not name:
        raise StoreError("Give the show a name.")
    if len(name) > MAX_NAME:
        raise StoreError(f"Keep the name under {MAX_NAME} characters.")
    if not isinstance(steps, list) or not steps:
        raise StoreError("A show needs at least one step.")
    if len(steps) > MAX_STEPS:
        raise StoreError(f"Keep a show under {MAX_STEPS} steps.")
    cleaned: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            raise StoreError(BAD_STEP)
        if "say" in step:
            one: dict[str, Any] = {"say": clean_text(str(step["say"]))}
            gestures = step.get("gestures")
            if gestures is not None:
                if (not isinstance(gestures, list) or len(gestures) > 2
                        or not all(isinstance(g, str) and g in movements for g in gestures)):
                    raise StoreError("Reachy doesn't know that movement.")
                one["gestures"] = list(gestures)
            if step.get("hide"):
                # From hiding there is no movement to make.
                one = {"say": one["say"], "hide": True}
        elif "dance" in step:
            if not isinstance(step["dance"], str) or step["dance"] not in dances:
                raise StoreError("Reachy doesn't know that dance.")
            one = {"dance": step["dance"]}
        elif "pause" in step:
            try:
                seconds = float(step["pause"])
            except (TypeError, ValueError):
                raise StoreError(BAD_STEP) from None
            if not 0 < seconds <= MAX_PAUSE:
                raise StoreError(f"Keep a pause under {MAX_PAUSE:.0f} seconds.")
            one = {"pause": seconds}
        else:
            raise StoreError(BAD_STEP)
        cleaned.append(one)
    return {"name": name, "steps": cleaned}


class Shows:
    """The shows, kept in one JSON file."""

    def __init__(self, home: Path, catalog: Any):
        self.path = Path(home) / "shows.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        names = catalog.names()
        # A dance with music is a step of its own, and no movement for a sentence.
        self._movements = {g["id"] for g in names if g["kind"] in ("emotion", "dance")}
        self._dances = {g["id"] for g in names if g["kind"] != "emotion"}
        self._lock = threading.RLock()
        self._all = self._load()

    def all(self) -> list[Show]:
        with self._lock:
            return list(self._all)

    def get(self, show_id: str) -> Show:
        with self._lock:
            for show in self._all:
                if show.id == show_id:
                    return show
        raise StoreError("That show no longer exists.")

    def replace(self, shows: list[dict[str, Any]]) -> list[Show]:
        """Keep these shows instead of the ones there were."""
        new = [Show(uuid.uuid4().hex[:12],
                    **_clean(s.get("name", ""), s.get("steps"), self._movements, self._dances))
               for s in shows]
        with self._lock:
            self._save(new)
        return new

    def _load(self) -> list[Show]:
        if not self.path.exists():
            return []
        try:
            data: Any = json.loads(self.path.read_text(encoding="utf-8"))
            return [Show(**s) for s in data["shows"]]
        except (ValueError, KeyError, TypeError):
            aside = self.path.with_name(f"shows.damaged-{time.time_ns()}.json")
            os.replace(self.path, aside)
            log.error("Could not read the shows file. Kept it as %s", aside.name)
            return []

    def _save(self, shows: list[Show]) -> None:
        temporary = self.path.with_suffix(".tmp")
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "shows": [asdict(s) for s in shows]}, f,
                      ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, self.path)
        self._all = shows


class Stage:
    """Plays one show at a time, step after step.

    A show ends at its last step, at Stop, or when Reachy is made to say or do something else.
    Stopping only a dance moves on to the next step.
    """

    def __init__(self, director: Any, performer: Any, catalog: Any,
                 note: Callable[..., None] | None = None, gap: float = GAP):
        self._director, self._performer, self._catalog = director, performer, catalog
        self._names = {g["id"]: g["label"] for g in catalog.names()}
        self._note = note or (lambda event, **fields: None)
        self._gap = gap
        self._lock = threading.RLock()
        self._run = 0
        self._now: dict[str, Any] | None = None
        self._player: threading.Thread | None = None
        self._listeners: list[Callable[[], None]] = []
        self.problem: str | None = None
        director.watch(self._noticed)

    def on_change(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def status(self) -> dict[str, Any] | None:
        """The show that is playing, and how far it is: None when there is none."""
        with self._lock:
            return dict(self._now) if self._now else None

    def start(self, show: Show) -> None:
        with self._lock:
            self._run += 1
            self.problem = None
            self._now = {"id": show.id, "name": show.name, "step": 0, "of": len(show.steps)}
            self._player = threading.Thread(target=self._play, args=(self._run, show),
                                            name="show", daemon=True)
            self._player.start()
        # The voices are made ahead, so that no step waits for its own.
        for step in show.steps:
            if "say" in step:
                try:
                    self._director.prepare(step["say"])
                except (StoreError, VoiceError):
                    pass
        self._changed()

    def stop(self) -> None:
        with self._lock:
            if self._now is None:
                return
            self._run += 1
            self._now = None
        self._changed()

    def close(self) -> None:
        self.stop()
        player = self._player
        if player:
            player.join(timeout=3)

    def _on(self, run: int) -> bool:
        return run == self._run

    def _noticed(self, event: str, **fields: Any) -> None:
        # Somebody had Reachy say or do something else: the show gives way.
        if event in ("said", "danced", "moved") and threading.current_thread() is not self._player:
            self.stop()

    def _play(self, run: int, show: Show) -> None:
        self._note("show_began", show=show.name, steps=len(show.steps))
        done = 0
        try:
            for number, step in enumerate(show.steps, 1):
                with self._lock:
                    if not self._on(run):
                        return
                    self._now = {**(self._now or {}), "step": number}
                self._changed()
                if "pause" in step:
                    self._wait(run, step["pause"])
                else:
                    if "say" in step:
                        self._director.say(step["say"], source="show",
                                           gestures=[HIDE] if step.get("hide")
                                           else step.get("gestures"))
                    else:
                        self._director.dance(step["dance"],
                                             self._names.get(step["dance"], step["dance"]),
                                             self._catalog.sound(step["dance"]))
                    while self._performer.busy() and self._on(run):
                        time.sleep(0.05)
                    self._wait(run, self._gap)
                done = number if self._on(run) else done
        except (VoiceError, StoreError) as e:
            self.problem = f"{e} The show stopped."
        except Exception:
            log.exception("The show stopped")
            self.problem = "Something went wrong in the show."
        finally:
            # A show that ends in hiding, or is stopped there, does not leave Reachy so.
            self._director.come_out()
            with self._lock:
                if self._on(run):
                    self._run += 1
                    self._now = None
            self._note("show_ended", show=show.name, steps_done=done, of=len(show.steps))
            self._changed()

    def _wait(self, run: int, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end and self._on(run):
            time.sleep(0.05)

    def _changed(self) -> None:
        for listener in self._listeners:
            try:
                listener()
            except Exception:
                log.exception("A listener failed")
