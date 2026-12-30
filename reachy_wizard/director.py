"""Turns typed text into something Reachy can perform, now or later."""

import hashlib
import logging
import os
import threading
import wave
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as NotReady
from pathlib import Path
from typing import Any

from .gestures import HIDE
from .performer import DUCK, HIDING
from .store import Sentence, Store, StoreError, VoiceChoice, clean_text
from .voices import KEY_NAMES, ElevenLabsQuickVoice, Voice, VoiceError

log = logging.getLogger("reachy_wizard.director")

_UNCHANGED: Any = object()
QUICK = ElevenLabsQuickVoice.QUICK
_LABELS = {"gemini": "Gemini", "elevenlabs": "ElevenLabs", QUICK: "ElevenLabs"}


class Director:
    def __init__(self, store: Store, services: Callable[[], dict[str, Voice]], picker: Any,
                 performer: Any, keep_clips: int = 100):
        self._store, self._services = store, services
        self._picker, self._performer = picker, performer
        self._keep = keep_clips
        self._clips = store.home / "audio"
        self._clips.mkdir(parents=True, exist_ok=True)
        self._recorders = ThreadPoolExecutor(4, "record")
        self._pickers = ThreadPoolExecutor(2, "pick")
        self._background = ThreadPoolExecutor(1, "background")
        self._lock = threading.RLock()
        self._recording: dict[str, Future[Path]] = {}
        self._picks: OrderedDict[str, Future[list[str]]] = OrderedDict()
        self._turn = 0
        self._voice_change = 0
        self._listeners: list[Callable[[], None]] = []
        self._watchers: list[Callable[..., None]] = []
        self.notice: str | None = None
        # Whether Reachy is in hiding, where a sentence can leave it until the next.
        self.hidden = False
        # Whether answers in a conversation are spoken with the quicker voice, to wait less.
        self.quick = bool(store.settings().get("quick"))

    def close(self) -> None:
        self.stop()
        self._voice_change += 1
        for pool in (self._recorders, self._pickers, self._background):
            pool.shutdown(wait=False, cancel_futures=True)

    def on_change(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def watch(self, watcher: Callable[..., None]) -> None:
        """Call `watcher(event, **details)` for everything Reachy is made to say or do."""
        self._watchers.append(watcher)

    def _tell(self, event: str, **details: Any) -> None:
        for watcher in self._watchers:
            try:
                watcher(event, **details)
            except Exception:
                log.exception("A watcher failed")

    # Speaking

    def prepare(self, text: str, voice: VoiceChoice | None = None) -> None:
        """Get a sentence ready while it is being typed. Problems wait until Say."""
        text = clean_text(text)
        self._pick(text)
        self._recorders.submit(self._prepare, text, voice)

    def _prepare(self, text: str, voice: VoiceChoice | None) -> None:
        try:
            self._record_now(text, self._resolve(voice))
        except VoiceError as e:
            log.info("Could not prepare a sentence: %s", e.code)

    def say(self, text: str, voice: VoiceChoice | None = None,
            gestures: list[str] | None = None, source: str = "typed") -> None:
        """Say this now. With `gestures` left out, a movement is chosen to fit the words."""
        text = clean_text(text)
        turn = self._take_turn()
        pick = self._pick(text) if gestures is None else None
        choice = self._resolve(voice)
        if source == "conversation" and self.quick and self.can_be_quick():
            choice = VoiceChoice(QUICK, choice.voice)
        clip = self._record_now(text, choice)
        if pick is not None:
            gestures = pick.result() if pick.done() else []
        self._perform(turn, text, clip, gestures or [], source=source)

    def can_be_quick(self) -> bool:
        """The quicker voice is the same ElevenLabs voice through another model."""
        voice = self.default_voice()
        try:
            return bool(voice and voice.provider == "elevenlabs" and QUICK in self._services())
        except VoiceError:
            return False

    def use_quick_voice(self, on: bool) -> None:
        self.quick = bool(on)
        self._store.update_settings(quick=self.quick)
        self._tell("quick_voice", on=self.quick)

    def play(self, sentence_id: str) -> None:
        turn = self._take_turn()
        sentence = self._store.sentence(sentence_id)
        clip = self._clips / sentence.audio if sentence.audio else None
        if clip is None or not _playable(clip):
            clip = self._record_now(sentence.text, self._resolve(sentence.voice))
            self._store.update_sentence(sentence_id, audio=clip.name)
        self._perform(turn, sentence.text, clip, sentence.gestures, sentence_id, source="saved")

    def preview(self, gestures: list[str]) -> None:
        self._perform(self._take_turn(), "Movement preview", None, gestures)

    def dance(self, gesture_id: str, name: str, music: Path | None = None) -> None:
        """A dance on its own, with its music if it has any."""
        turn = self._take_turn()
        with self._lock:
            if turn != self._turn:
                return
            self.come_out()
            self._performer.perform(name, music, [gesture_id], sentence_id=gesture_id, dance=True)
            self._tell("danced", dance=gesture_id, music=music is not None)

    def stop(self) -> None:
        with self._lock:
            self._turn += 1
            self._performer.stop()
            self.come_out()
        self._tell("stopped")

    def come_out(self) -> None:
        """Out of hiding, if Reachy is there."""
        with self._lock:
            if self.hidden:
                self.hidden = False
                self._performer.lean(None)

    def _take_turn(self) -> int:
        with self._lock:
            self._turn += 1
            return self._turn

    def _perform(self, turn: int, text: str, clip: Path | None, gestures: list[str],
                 sentence_id: str | None = None, source: str = "typed") -> None:
        # Stop, or a newer press, may have come while this was being recorded.
        with self._lock:
            if turn != self._turn:
                return
            if HIDE in gestures:
                # Each time, because a conversation may have had Reachy look up meanwhile.
                self.hidden = True
                self._performer.lean(HIDING, DUCK)
            else:
                # Straight into the sentence's own movement, with no stop at rest.
                self.come_out()
            self._performer.perform(text, clip, [g for g in gestures if g != HIDE],
                                    sentence_id=sentence_id)
            if clip is None:
                self._tell("moved", gestures=gestures)
            else:
                self._tell("said", text=text, source=source, sentence=sentence_id,
                           gestures=gestures, recording=clip.name)

    # Saving

    def save(self, section_id: str, text: str, voice: VoiceChoice | None = None) -> Sentence:
        text = clean_text(text)
        if section_id not in [s.id for s in self._store.sections()]:
            raise StoreError("That section no longer exists.")
        pick = self._pick(text)
        clip = self._record_now(text, self._resolve(voice))
        return self._store.add_sentence(section_id, text, gestures=_wait(pick), voice=voice,
                                        audio=clip.name)

    def edit(self, sentence_id: str, text: str = _UNCHANGED,
             voice: VoiceChoice | None = _UNCHANGED,
             gestures: list[str] | None = _UNCHANGED) -> Sentence:
        """Change a sentence. `gestures=None` goes back to choosing automatically."""
        old = self._store.sentence(sentence_id)
        new_text = old.text if text is _UNCHANGED else clean_text(text)
        new_voice = old.voice if voice is _UNCHANGED else voice
        changes: dict[str, Any] = {}
        if new_text != old.text or new_voice != old.voice:
            pick = self._pick(new_text)
            changes = {"text": new_text, "voice": new_voice,
                       "audio": self._record_now(new_text, self._resolve(new_voice)).name}
            if new_text != old.text and not old.gesture_locked:
                changes["gestures"] = _wait(pick)
        if gestures is None:
            changes |= {"gestures": _wait(self._pick(new_text)), "gesture_locked": False}
        elif gestures is not _UNCHANGED:
            changes |= {"gestures": gestures, "gesture_locked": True}
        return self._store.update_sentence(sentence_id, **changes)

    # The default voice

    def default_voice(self) -> VoiceChoice | None:
        saved = self._store.settings().get("voice")
        return VoiceChoice(**saved) if saved else None

    def set_default_voice(self, voice: VoiceChoice) -> None:
        """Use this voice from now on, and re-record sentences that follow the default."""
        voice = self._resolve(voice)
        with self._lock:
            self._voice_change += 1
            change = self._voice_change
        self._store.update_settings(voice={"provider": voice.provider, "voice": voice.voice})
        self.notice = None
        self._background.submit(self._follow_default, change, voice)

    def _follow_default(self, change: int, voice: VoiceChoice) -> None:
        try:
            waiting = [x for s in self._store.sections() for x in s.sentences if x.voice is None]
            for sentence in waiting:
                if change != self._voice_change:
                    return
                clip = self._record_now(sentence.text, voice)
                try:
                    now = self._store.sentence(sentence.id)
                    if now.text == sentence.text and now.voice is None:
                        self._store.update_sentence(sentence.id, audio=clip.name)
                except StoreError:
                    continue  # deleted meanwhile
        except VoiceError as e:
            self.notice = f"Some saved sentences still use the old voice. {e}"
        except Exception:
            log.exception("Re-recording stopped")
            self.notice = "Some saved sentences still use the old voice."
        for listener in self._listeners:
            listener()

    def _resolve(self, voice: VoiceChoice | None) -> VoiceChoice:
        services = self._services()
        voice = voice or self.default_voice()
        if voice is None:
            if not services:
                raise VoiceError("Add a Gemini or ElevenLabs key to keys.json first.", "NO_KEY")
            provider, service = next(iter(services.items()))
            choices = service.voices()
            if not choices:
                raise VoiceError(f"{service.label} has no voices in this account.", "FAILED")
            voice = VoiceChoice(provider, choices[0]["id"])
            self._store.update_settings(voice={"provider": provider, "voice": voice.voice})
        if voice.provider not in services:
            label = _LABELS.get(voice.provider, voice.provider)
            name = KEY_NAMES.get("elevenlabs" if voice.provider == QUICK else voice.provider,
                                 "its key")
            raise VoiceError(f"Add {name} to keys.json to use {label}.", "NO_KEY")
        return voice

    # Recordings and gesture choices

    def _record_now(self, text: str, voice: VoiceChoice) -> Path:
        name = hashlib.sha256(
            "\0".join((voice.provider, voice.voice, text)).encode()).hexdigest()[:32] + ".wav"
        path = self._clips / name
        with self._lock:
            running = self._recording.get(name)
            if running is None:
                if _playable(path):
                    os.utime(path)
                    return path
                mine: Future[Path] = Future()
                self._recording[name] = mine
        if running is not None:
            return running.result()
        try:
            data = self._services()[voice.provider].speak(text, voice.voice)
            temporary = path.with_suffix(".part")
            with open(temporary, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        except BaseException as e:
            with self._lock:
                del self._recording[name]
            mine.set_exception(e)
            raise
        with self._lock:
            del self._recording[name]
        mine.set_result(path)
        self._trim()
        return path

    def _trim(self) -> None:
        saved = {x.audio for s in self._store.sections() for x in s.sentences}
        spare = [p for p in self._clips.glob("*.wav") if p.name not in saved]
        try:
            spare.sort(key=lambda p: p.stat().st_mtime_ns)
            for old in spare[:max(0, len(spare) - self._keep)]:
                old.unlink(missing_ok=True)
        except OSError as e:
            log.info("Could not tidy old recordings: %s", e)

    def _pick(self, text: str) -> "Future[list[str]]":
        with self._lock:
            pick = self._picks.get(text)
            # A finished empty answer is usually a failure, so ask again.
            if pick is None or (pick.done() and (pick.exception() or not pick.result())):
                pick = self._pickers.submit(self._picker.pick, text)
                self._picks[text] = pick
                while len(self._picks) > 200:
                    self._picks.popitem(last=False)
            return pick


def _playable(clip: Path) -> bool:
    """False if the recording is missing or was damaged, say by a power cut."""
    try:
        with wave.open(str(clip)) as w:
            return w.getnframes() > 0
    except (OSError, EOFError, wave.Error):
        return False


def _wait(pick: "Future[list[str]]") -> list[str]:
    try:
        return pick.result(timeout=6)
    except NotReady:
        return []
