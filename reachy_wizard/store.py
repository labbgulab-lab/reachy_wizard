"""Sections, sentences and settings, kept in one JSON file."""

import copy
import json
import logging
import os
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger("reachy_wizard.store")

MAX_TEXT = 600
MAX_NAME = 40
FIRST_SECTIONS = ("Opening", "Questions", "Closing")


class StoreError(Exception):
    """Something the person using the app can fix."""


@dataclass
class VoiceChoice:
    provider: str
    voice: str


@dataclass
class Sentence:
    id: str
    text: str
    gestures: list[str] = field(default_factory=list)
    gesture_locked: bool = False
    voice: VoiceChoice | None = None
    audio: str | None = None

    @property
    def gesture(self) -> str | None:
        return self.gestures[0] if self.gestures else None


@dataclass
class Section:
    id: str
    name: str
    sentences: list[Sentence] = field(default_factory=list)


def clean_text(text: str) -> str:
    text = text.strip()
    if not text:
        raise StoreError("Type a sentence first.")
    if len(text) > MAX_TEXT:
        raise StoreError(f"Keep it under {MAX_TEXT} characters.")
    return text


def _clean_name(name: str) -> str:
    name = " ".join(name.split())
    if not name:
        raise StoreError("Give the section a name.")
    if len(name) > MAX_NAME:
        raise StoreError(f"Keep the name under {MAX_NAME} characters.")
    return name


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


class Store:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = self.home / "sentences.json"
        self._lock = threading.RLock()
        self._sections, self._settings = self._load()

    # Reading

    def sections(self) -> list[Section]:
        with self._lock:
            return copy.deepcopy(self._sections)

    def sentence(self, sentence_id: str) -> Sentence:
        with self._lock:
            return copy.deepcopy(self._find(self._sections, sentence_id)[1])

    def settings(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._settings)

    # Sections

    def add_section(self, name: str) -> Section:
        section = Section(_new_id(), _clean_name(name))
        with self._change() as (sections, _):
            sections.append(section)
        return copy.deepcopy(section)

    def rename_section(self, section_id: str, name: str) -> None:
        name = _clean_name(name)
        with self._change() as (sections, _):
            self._section(sections, section_id).name = name

    def move_section(self, section_id: str, index: int) -> None:
        with self._change() as (sections, _):
            section = self._section(sections, section_id)
            sections.remove(section)
            sections.insert(max(0, index), section)

    def delete_section(self, section_id: str) -> None:
        with self._change() as (sections, _):
            sections.remove(self._section(sections, section_id))

    # Sentences

    def add_sentence(self, section_id: str, text: str, **fields: Any) -> Sentence:
        sentence = Sentence(_new_id(), clean_text(text), **fields)
        with self._change() as (sections, _):
            self._section(sections, section_id).sentences.append(sentence)
        return copy.deepcopy(sentence)

    def update_sentence(self, sentence_id: str, **changes: Any) -> Sentence:
        if "text" in changes:
            changes["text"] = clean_text(changes["text"])
        with self._change() as (sections, _):
            sentence = self._find(sections, sentence_id)[1]
            for name, value in changes.items():
                if name not in Sentence.__dataclass_fields__ or name == "id":
                    raise TypeError(f"unknown field {name}")
                setattr(sentence, name, value)
            return copy.deepcopy(sentence)

    def move_sentence(self, sentence_id: str, section_id: str, index: int) -> None:
        with self._change() as (sections, _):
            source, sentence = self._find(sections, sentence_id)
            target = self._section(sections, section_id)
            source.sentences.remove(sentence)
            target.sentences.insert(max(0, index), sentence)

    def delete_sentence(self, sentence_id: str) -> None:
        with self._change() as (sections, _):
            section, sentence = self._find(sections, sentence_id)
            section.sentences.remove(sentence)

    # Settings

    def update_settings(self, **changes: Any) -> None:
        with self._change() as (_, settings):
            settings.update(changes)

    # Inside

    @staticmethod
    def _section(sections: list[Section], section_id: str) -> Section:
        for section in sections:
            if section.id == section_id:
                return section
        raise StoreError("That section no longer exists.")

    @staticmethod
    def _find(sections: list[Section], sentence_id: str) -> tuple[Section, Sentence]:
        for section in sections:
            for sentence in section.sentences:
                if sentence.id == sentence_id:
                    return section, sentence
        raise StoreError("That sentence no longer exists.")

    def _change(self) -> "_Change":
        return _Change(self)

    def _load(self) -> tuple[list[Section], dict[str, Any]]:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                sections = [
                    Section(s["id"], s["name"], [self._read_sentence(x) for x in s["sentences"]])
                    for s in data["sections"]
                ]
                return sections, dict(data["settings"])
            except (ValueError, KeyError, TypeError, AttributeError):
                aside = self.path.with_name(f"sentences.damaged-{time.time_ns()}.json")
                os.replace(self.path, aside)
                log.error("Could not read the sentence file. Kept it as %s", aside.name)
        return [Section(_new_id(), name) for name in FIRST_SECTIONS], {}

    @staticmethod
    def _read_sentence(data: dict[str, Any]) -> Sentence:
        data = dict(data)
        voice = data.pop("voice", None)
        return Sentence(**data, voice=VoiceChoice(**voice) if voice else None)

    def _write(self, sections: list[Section], settings: dict[str, Any]) -> None:
        data = {"version": 1, "sections": [asdict(s) for s in sections], "settings": settings}
        temporary = self.path.with_suffix(".tmp")
        with open(temporary, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temporary, self.path)


class _Change:
    """Edit a copy, and keep it only once it is safely on disk."""

    def __init__(self, store: Store):
        self.store = store

    def __enter__(self) -> tuple[list[Section], dict[str, Any]]:
        self.store._lock.acquire()
        self.sections = copy.deepcopy(self.store._sections)
        self.settings = copy.deepcopy(self.store._settings)
        return self.sections, self.settings

    def __exit__(self, kind: Any, error: Any, trace: Any) -> None:
        try:
            if kind is None:
                self.store._write(self.sections, self.settings)
                self.store._sections = self.sections
                self.store._settings = self.settings
        finally:
            self.store._lock.release()
