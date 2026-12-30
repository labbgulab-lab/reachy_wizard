"""A spoken conversation: Reachy listens, a language model answers, and Reachy says it.

What the other person said comes from Reachy's microphone, or from the person running the app,
who can press or type it when the microphone misses it. With the camera switched on, the model
also gets one picture from Reachy's camera with each thing that was said.

Reachy does not listen while it speaks, so it never answers its own voice. That also means
nobody can interrupt it by talking; the Stop button does that.
"""

import base64
import io
import json
import logging
import os
import queue
import random
import threading
import time
import wave
from collections import deque
from collections.abc import Callable
from typing import Any

import httpx
import numpy as np

from reachy_mini.utils import create_head_pose

from .performer import REST
from .personalities import Personalities, Personality
from .store import StoreError, clean_text
from .voices import VoiceError, _Service

log = logging.getLogger("reachy_wizard.talk")

LANGUAGE = os.environ.get("REACHY_WIZARD_LANGUAGE", "he")
KEPT_TURNS = 40
SHOWN_TURNS = 12
# How long after Reachy's last sound the room may still be ringing with it.
ECHO = 0.4
NO_KEY = "Add OPENAI_API_KEY to keys.json to hold a conversation."
# Stands for a turn in which the other person said nothing.
SILENCE = "(no answer)"
# Stands for the moment a dance that Reachy was asked for has ended.
DANCED = "(the dance is over)"
MAX_OPTIONS = 4
# Following a voice: how far the head turns to a side, the smallest turn worth making, how many
# readings of a voice it takes to believe them, how old they may be, and how long the head is
# left to arrive before the next ones count. Degrees and seconds.
FAR, NUDGE, ENOUGH, RECENT, ARRIVING = 40.0, 8.0, 4, 1.5, 1.0


def listening_pose(chance: random.Random, side: int, facing: float = 0.0
                   ) -> tuple[Any, Any, float]:
    """A small lean towards whoever is speaking, never quite the same twice.

    `side` is 1 or -1. Everything stays within a few degrees: it should look like attention,
    not like a gesture. `facing` is where the speaker is, in degrees to the left of straight
    ahead, for when Reachy knows.
    """
    head = create_head_pose(roll=side * chance.uniform(3, 7), pitch=chance.uniform(-3, 2),
                            yaw=facing + side * chance.uniform(-2, 5), degrees=True)
    # Further out only: upright antennas shake.
    antennas = np.array(REST[1]) * [chance.uniform(1, 2.4), chance.uniform(1, 2.4)]
    return head, antennas, 0.0
NO_MICROPHONE = "Can't use Reachy's microphone. Is another app using it?"
FRAME = (
    "You are the voice of Reachy Mini, a small robot with a head and two antennas and no arms "
    "or hands, in a live spoken conversation. What you write is said aloud by the robot, so "
    "write only the words to say: no emoji, no lists, no stage directions. Say one or two "
    "short sentences at a time, in the language the instructions below are written in.\n"
    "What the other person says reaches you through speech recognition, which mishears, most "
    "of all children and in noisy rooms. When a message makes no sense, say you did not hear "
    "well and ask again instead of guessing.\n"
    f'A message that is exactly "{SILENCE}" means the person stayed silent: encourage them '
    "gently, make it easier, or move on. Never mention that message.\n"
    'Answer with a JSON object and nothing else: {"say": "<what Reachy says now>", '
    '"movement": "<one id from the list below, or an empty string>", "answers": ["<up to four '
    'short things the person is most likely to say back, in their own words>"], "show": "<one '
    'id from the list of shows below, or an empty string>"}. Choose the '
    "movement a warm, lively speaker would make, and a dance only for playful or celebratory "
    "moments. The answers are shown as buttons to someone who can press one when the "
    "microphone misses what was said.\n"
    "Shows are whole dances with music that Reachy performs right after saying its sentence. "
    "They are part of every conversation, whatever the instructions further down are about. "
    "When the person asks whether Reachy can dance, or asks it to dance, without naming a "
    "dance: in that same answer name two or three from the list, the shorter ones first, and "
    "ask which one they want, instead of asking what kind of dance. A name on the list that "
    "is already in the conversation's language is said and written exactly as it stands "
    "there, letter for letter, every time. A name in another language is never left in its "
    "own letters: write it as it sounds in the letters of the conversation's language, "
    "shortened to what a child would call it (in Hebrew, Spice girls is ספייס גירלס). Put "
    "the names you offer in "
    "the answers. The person's words reach you misspelled: a name that sounds like one on "
    "the list is that one. When the person names or picks "
    'a dance that is on the list: say one short eager sentence and give its id as "show" in '
    "that same answer, without asking again. Leave \"show\" empty in every other answer, and "
    "when asked for a dance that is not on the list, say kindly that Reachy does not know "
    "that one yet and name two that it does.\n"
    f'A message that is exactly "{DANCED}" means Reachy has just finished dancing: say one '
    "short happy sentence about it and go on with the conversation. Never mention that "
    "message.\n\n"
    "Movements:\n%s\n\nShows:\n%s\n\nInstructions for this conversation:\n%s"
)
OPEN = "(The conversation starts now. Greet the person and begin.)"
SEEING = (
    "\n\nReachy can see: the picture with the last message is what its camera sees right now. "
    "Use it the way a friend's eyes are used: notice a smile, a wave, a colour, or what the "
    "person is doing in the game, and only now and then. Never remark on anyone's body, health, "
    "age, bandages or medical equipment, never guess who somebody is, and do not describe the "
    "room. If the picture is dark or shows nobody, carry on without mentioning it."
)


class Segmenter:
    """Cuts a stream of sound into the stretches where somebody spoke."""

    STEP = 0.02

    # Reachy's microphone is faint: a silent room measures 0.0001 and speech from across a
    # table 0.003, where 1 is the loudest sound it can hold.
    def __init__(self, rate: int = 16000, quiet: float = 0.8, lead: float = 0.4,
                 shortest: float = 0.3, longest: float = 20.0, least: float = 0.0005):
        self._size = max(1, round(rate * self.STEP))
        self._quiet, self._longest = round(quiet / self.STEP), round(longest / self.STEP)
        self._shortest, self._lead, self._least = round(shortest / self.STEP), round(lead / self.STEP), least
        self._noise = least
        self.reset()

    def reset(self) -> None:
        """Forget anything half heard. What the room sounds like is kept."""
        self._rest = np.zeros(0, np.float32)
        self._before: deque[Any] = deque(maxlen=self._lead)
        self._speech: list[Any] | None = None
        # How loud each piece was: of the moments before speech, then of the speech itself.
        self._levels: deque[float] | list[float] = deque(maxlen=self._lead)
        self._loud = self._voiced = self._silent = 0

    @property
    def speaking(self) -> bool:
        """Whether somebody is in the middle of saying something. A click or a cough is not."""
        return self._speech is not None and self._voiced >= self._shortest

    def feed(self, sound: Any) -> list[Any]:
        """Add sound, as samples between -1 and 1. Returns whatever was finished being said."""
        sound = np.concatenate([self._rest, np.asarray(sound, np.float32).reshape(-1)])
        whole = len(sound) // self._size * self._size
        self._rest = sound[whole:]
        said = [self._step(sound[at:at + self._size]) for at in range(0, whole, self._size)]
        return [s for s in said if s is not None]

    def _step(self, piece: Any) -> Any | None:
        level = float(np.sqrt(np.mean(piece * piece)))
        loud = level > max(self._noise * 3, self._least)
        if self._speech is None:
            # Quiet is believed at once, noise only slowly: a word must not become the room.
            self._noise += (level - self._noise) * (0.2 if level < self._noise else 0.01)
            self._before.append(piece)
            self._levels.append(level)
            self._loud = self._loud + 1 if loud else 0
            if self._loud >= 5:
                self._speech, self._voiced, self._silent = list(self._before), self._loud, 0
                self._levels = list(self._levels)
            return None
        self._speech.append(piece)
        self._levels.append(level)
        if len(self._levels) >= 50:
            # A person pauses between words, and the quietest tenth of what they say is the
            # room. When that is louder than the room was thought to be, as when a fan started
            # or the conversation has only just begun, the room is what was heard.
            room = float(np.percentile(self._levels, 10))
            if room > self._noise:
                self._noise = room
                bar = max(room * 3, self._least)
                loud, self._voiced = level > bar, sum(1 for was in self._levels if was > bar) - loud
        self._voiced += loud
        self._silent = 0 if loud else self._silent + 1
        too_long = len(self._speech) >= self._longest
        if self._silent < self._quiet and not too_long:
            return None
        speech, voiced, silent = self._speech, self._voiced, self._silent
        if too_long:
            # Something loud that never pauses is the room, not a person.
            self._noise = float(np.sqrt(np.mean(np.concatenate(speech[-50:]) ** 2)))
        self.reset()
        if voiced < self._shortest:
            return None
        # Leave a little of the silence on the end, as a person's last word fades into it.
        return np.concatenate(speech[:len(speech) - max(0, silent - 10)])


class Ears:
    """Reads Reachy's microphone and hands over each thing somebody said."""

    def __init__(self, robot: Any, heard: Callable[[Any, int], None], deaf: Callable[[], bool],
                 speaking: Callable[[bool], None] | None = None):
        """`speaking` is told when somebody starts to speak, and when that is over."""
        self._media, self._heard, self._deaf = robot.media, heard, deaf
        self._speaking = speaking or (lambda on: None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._media.audio is None:
            raise VoiceError(NO_MICROPHONE, "FAILED")
        self._media.start_recording()
        self._stop.clear()
        self._thread = threading.Thread(target=self._listen, name="ears", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        # Not stop_recording: in the SDK the microphone and the speaker are one line, and
        # closing it would silence Reachy too.
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)

    def _listen(self) -> None:
        rate = self._media.get_input_audio_samplerate()
        segmenter = Segmenter(rate)
        was_deaf, speaking = True, False

        def tell(now: bool) -> bool:
            if now != speaking:
                self._speaking(now)
            return now

        while not self._stop.is_set():
            try:
                sound = self._media.get_audio_sample()
            except Exception:
                log.exception("The microphone stopped")
                break
            if sound is None:
                self._stop.wait(0.01)
                continue
            # Read even while deaf, so that old sound never waits in the line.
            if self._deaf():
                was_deaf, speaking = True, tell(False)
                continue
            if was_deaf:
                segmenter.reset()
                was_deaf = False
            for said in segmenter.feed(sound[:, 0] if sound.ndim == 2 else sound):
                log.info("Heard %.1f seconds of sound, as loud as %.4f", len(said) / rate,
                         float(np.sqrt(np.mean(said * said))))
                # Before the news that the speaking is over, so that Reachy is seen to keep
                # attending while the answer is made.
                self._heard(said, rate)
            speaking = tell(segmenter.speaking)
        tell(False)


class _OpenAI(_Service):
    label = "OpenAI"
    key_header = "Authorization"
    base = "https://api.openai.com/v1"

    def __init__(self, key: str, http: httpx.Client | None = None):
        super().__init__(f"Bearer {key}", http or httpx.Client(timeout=httpx.Timeout(25, connect=6)))

    def _failed(self) -> VoiceError:
        return VoiceError("OpenAI couldn't answer. Try again.", "FAILED")


class Hearing(_OpenAI):
    """Turns what was heard into words."""

    model = "gpt-transcribe"

    def words(self, sound: Any, rate: int) -> str:
        reply = self._request(
            "POST", f"{self.base}/audio/transcriptions",
            data={"model": self.model, "language": LANGUAGE},
            files={"file": ("heard.wav", _wav(sound, rate), "audio/wav")})
        try:
            return str(reply.json()["text"]).strip()
        except (ValueError, KeyError, TypeError):
            raise self._failed() from None


class Mind(_OpenAI):
    """Decides what Reachy says next, and how it moves."""

    model = os.environ.get("REACHY_WIZARD_MODEL") or "gpt-5.4-mini"
    # Thinking it over first would keep the other person waiting.
    options: dict[str, Any] = {"reasoning_effort": "none"}

    def answer(self, instructions: str, turns: list[dict[str, str]],
               known: Callable[[str], bool], picture: bytes | None = None
               ) -> tuple[str, list[str], list[str], str]:
        """What to say, the movement to make, what the person may say back, and a show to start.

        `picture` is a JPEG of what Reachy sees as the last thing was said.
        """
        messages: list[dict[str, Any]] = list(turns) or [{"role": "user", "content": OPEN}]
        if picture and messages[-1]["role"] == "user":
            seen = "data:image/jpeg;base64," + base64.b64encode(picture).decode()
            messages[-1] = {"role": "user", "content": [
                {"type": "text", "text": messages[-1]["content"]},
                {"type": "image_url", "image_url": {"url": seen, "detail": "low"}}]}
            instructions += SEEING
        reply = self._request("POST", f"{self.base}/chat/completions", json={
            "model": self.model,
            "messages": [{"role": "system", "content": instructions}, *messages],
            "response_format": {"type": "json_object"},
            "max_completion_tokens": 400,
            **self.options,
        })
        try:
            answer = json.loads(reply.json()["choices"][0]["message"]["content"])
            say, movement = str(answer["say"]).strip(), answer.get("movement")
            likely, show = answer.get("answers"), answer.get("show")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise self._failed() from None
        if not say:
            raise self._failed()
        options = [o.strip()[:60] for o in likely if isinstance(o, str) and o.strip()] \
            if isinstance(likely, list) else []
        return (say, [movement] if isinstance(movement, str) and known(movement) else [],
                options[:MAX_OPTIONS], show.strip() if isinstance(show, str) else "")


class Conversation:
    """One conversation at a time, which the person running the app starts, pauses and ends.

    States: off, listening, hearing (turning sound into words), thinking, speaking, dancing,
    paused.
    """

    def __init__(self, director: Any, performer: Any, personalities: Personalities,
                 key: Callable[[], str | None], catalog: Any,
                 ears: Callable[[Callable[[Any, int], None], Callable[[], bool]], Any],
                 note: Callable[..., None] | None = None,
                 hearing: Any = None, mind: Any = None,
                 eyes: Callable[[], bytes | None] | None = None, seeing: bool = False,
                 compass: Any = None, following: bool = False,
                 clock: Callable[[], float] = time.monotonic):
        self._director, self._performer, self._personalities = director, performer, personalities
        self._key, self._catalog, self._make_ears = key, catalog, ears
        self._note = note or (lambda event, **fields: None)
        self._hearing, self._mind, self._made_for = hearing, mind, None
        self._given = hearing is not None and mind is not None
        self._lock = threading.RLock()
        self._state = "off"
        self._personality: Personality | None = None
        self._instructions = ""
        self._turns: list[dict[str, str]] = []
        self._options: list[str] = []
        # The dances Reachy can be asked for in this conversation, by id.
        self._shows: dict[str, str] = {}
        self._microphone = True
        self._chance, self._side = random.Random(), 1
        # `eyes` gives a JPEG of what Reachy sees. `seeing` is whether the model is shown it.
        self._eyes, self._seeing = eyes, bool(seeing and eyes)
        # `compass` tells where a voice comes from. `following` is whether Reachy turns to it.
        self._compass, self._following = compass, bool(following and compass)
        self._clock = clock
        # Where Reachy faces while it listens, whether it is leaning in, the voices heard
        # lately (when, and where from), and when the head last set off to a new side.
        self._facing, self._leaning = 0.0, False
        self._voices: list[tuple[float, float]] = []
        self._turned = float("-inf")
        self._ears: Any = None
        self._run = 0
        self._spoke = 0.0
        self._listeners: list[Callable[[], None]] = []
        self._jobs: queue.Queue[Any] = queue.Queue()
        self.problem: str | None = None
        self._worker = threading.Thread(target=self._work, name="conversation", daemon=True)
        self._worker.start()
        self._closed = threading.Event()
        self._watcher: threading.Thread | None = None
        if compass:
            self._watcher = threading.Thread(target=self._watch, name="following", daemon=True)
            self._watcher.start()
        director.watch(self._noticed)

    def on_change(self, listener: Callable[[], None]) -> None:
        self._listeners.append(listener)

    def ready(self) -> bool:
        return self._given or bool(self._key())

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"ready": self.ready(), "state": self._state,
                    "personality": self._personality.id if self._personality else None,
                    "turns": [{"who": "reachy" if t["role"] == "assistant" else "person",
                               "text": t["content"]} for t in self._turns[-SHOWN_TURNS:]],
                    "options": list(self._options), "microphone": self._microphone,
                    "can_see": self._eyes is not None, "camera": self._seeing,
                    "can_follow": self._compass is not None, "following": self._following,
                    "problem": self.problem}

    # What the person running the app does

    def start(self, personality_id: str) -> None:
        personality = self._personalities.get(personality_id)
        self._services()
        self.end()
        ears = self._make_ears(self._heard, self._deaf, self._attend)
        ears.start()
        self._note("conversation_began", personality=personality.name,
                   instructions=personality.instructions, opening=personality.opening,
                   model=getattr(self._mind, "model", None), language=LANGUAGE)
        with self._lock:
            self._run += 1
            self._ears, self._personality, self._turns, self.problem = ears, personality, [], None
            self._options = []
            shows = self._catalog.whole_dances()
            self._shows = {i: name for i, name, _ in shows}
            listed = "\n".join(f"{i}: {name}, {round(seconds)} seconds"
                               for i, name, seconds in shows) or "(none)"
            self._instructions = FRAME % (self._catalog.menu(), listed, personality.instructions)
            self._state = "speaking"
            self._jobs.put(("open", self._run))
        self._changed()

    def pause(self) -> None:
        """Stop answering until resumed. What was said so far is remembered."""
        with self._lock:
            if self._state in ("off", "paused"):
                return
            self._run += 1
            self._state = "paused"
        self._let_go()
        self._note("conversation_paused")
        self._changed()

    def resume(self) -> None:
        with self._lock:
            if self._state != "paused":
                return
            self._state, self.problem = "listening", None
        self._note("conversation_resumed")
        self._changed()

    def tell(self, text: str | None) -> None:
        """Answer for the other person, as pressed or typed. None means they said nothing."""
        text = SILENCE if text is None else clean_text(text)
        with self._lock:
            if self._state == "off":
                raise StoreError("Start a conversation first.")
            # Whatever the microphone was making of the room, this is what was said.
            self._run += 1
            self._state, self.problem, self._options = "thinking", None, []
            self._turns = [*self._turns, {"role": "user", "content": text}][-KEPT_TURNS:]
            self._jobs.put(("told", self._run, text))
        self._lean_in()
        self._changed()

    def use_microphone(self, on: bool) -> None:
        """With the microphone off, only pressed and typed answers count."""
        with self._lock:
            self._microphone = bool(on)
        self._note("microphone", on=self._microphone)
        self._changed()

    def use_camera(self, on: bool) -> None:
        """With the camera on, the model gets a picture with each thing that is said."""
        with self._lock:
            self._seeing = bool(on and self._eyes)
        self._note("camera", on=self._seeing)
        self._changed()

    def use_following(self, on: bool) -> None:
        """With this on, Reachy turns its head towards whoever is speaking."""
        with self._lock:
            self._following = bool(on and self._compass)
        self._note("following", on=self._following)
        self._changed()

    def _look(self) -> bytes | None:
        if not (self._seeing and self._eyes):
            return None
        try:
            return self._eyes() or None
        except Exception:
            log.exception("The camera gave no picture")
            return None

    def end(self) -> None:
        with self._lock:
            if self._state == "off":
                return
            self._run += 1
            self._state, ears, self._ears = "off", self._ears, None
        if ears:
            ears.stop()
        self._let_go()
        self._note("conversation_ended")
        self._changed()

    def close(self) -> None:
        self.end()
        self._closed.set()
        self._jobs.put(None)
        self._worker.join(timeout=3)
        if self._watcher:
            self._watcher.join(timeout=3)

    # Hearing and answering

    def _deaf(self) -> bool:
        if self._performer.busy():
            self._spoke = time.monotonic()
            return True
        return (not self._microphone or self._state != "listening"
                or time.monotonic() - self._spoke < ECHO)

    def _heard(self, sound: Any, rate: int) -> None:
        with self._lock:
            if self._state != "listening" or not self._microphone:
                return
            self._state = "hearing"
            self._jobs.put(("heard", self._run, sound, rate))
        self._changed()

    def _attend(self, speaking: bool) -> None:
        """Lean in while somebody speaks, and stay there until Reachy answers."""
        with self._lock:
            listening = self._state == "listening"
        if speaking:
            self._lean_in()
        elif listening:
            # It came to nothing: a noise, or words too short to be an answer.
            self._let_go()

    def _lean_in(self) -> None:
        if getattr(self._director, "hidden", False):
            # In hiding until the next sentence, whoever speaks meanwhile.
            return
        self._side = -self._side if self._chance.random() < 0.7 else self._side
        self._leaning = True
        self._performer.lean(listening_pose(self._chance, self._side, self._facing))

    def _let_go(self) -> None:
        """Back to rest, facing ahead."""
        with self._lock:
            self._facing, self._leaning, self._voices = 0.0, False, []
        self._performer.lean(None)

    # Turning to the voice

    def _watch(self) -> None:
        while not self._closed.wait(0.1):
            try:
                self._follow()
            except Exception:
                log.exception("Could not follow the voice")

    def _follow(self) -> None:
        """One look at where the voice is, and a turn of the head if it has moved.

        Only while Reachy leans in to somebody speaking: its own voice and other sounds
        do not count. The head turns once enough readings agree, and by all of the way,
        so that the next readings say how far off it still is.
        """
        with self._lock:
            listening = self._following and self._leaning and self._state == "listening"
        if not listening or self._performer.busy():
            return
        now = self._clock()
        if now - self._turned < ARRIVING:
            return
        heard = self._compass.voice()
        with self._lock:
            if not self._leaning:
                return
            if heard is not None:
                self._voices.append((now, self._facing + heard))
            self._voices = [(at, where) for at, where in self._voices if now - at <= RECENT]
            if len(self._voices) < ENOUGH:
                return
            places = sorted(where for _, where in self._voices)
            towards = max(-FAR, min(FAR, places[len(places) // 2]))
            if abs(towards - self._facing) < NUDGE:
                return
            self._facing, self._voices, self._turned = towards, [], now
            self._performer.lean(listening_pose(self._chance, self._side, towards))

    def _noticed(self, event: str, **fields: Any) -> None:
        """Whatever Reachy says is part of the conversation, also when a person chose it."""
        if event != "said":
            return
        with self._lock:
            if self._state == "off":
                return
            self._turns = [*self._turns, {"role": "assistant", "content": fields["text"]}][-KEPT_TURNS:]
            if fields.get("source") != "conversation" and self._state != "paused":
                # The person running the app spoke for Reachy: drop any answer on its way.
                self._run += 1
                self._state = "listening"
        # The sentence's own movement starts from the lean, and ends at rest, unless the
        # sentence leaves Reachy in hiding.
        if not getattr(self._director, "hidden", False):
            self._let_go()
        self._changed()

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            kind, run, *rest = job
            try:
                if kind == "open":
                    self._open(run)
                elif kind == "told":
                    self._note("heard", text=rest[0], by="hand")
                    self._reply(run)
                else:
                    self._answer(run, *rest)
            except VoiceError as e:
                self._fail(run, str(e))
            except Exception:
                log.exception("The conversation stopped")
                self._fail(run, "Something went wrong in the conversation.")

    def _open(self, run: int) -> None:
        opening = self._personality.opening if self._personality else ""
        if opening:
            movement = self._personality.movement if self._personality else ""
            self._say(run, opening, [movement] if self._known(movement) else None, [])
        else:
            self._say(run, *self._services()[1].answer(self._instructions, [], self._known,
                                                       self._look()))

    def _answer(self, run: int, sound: Any, rate: int) -> None:
        began = time.monotonic()
        text = self._services()[0].words(sound, rate)
        words = any(c.isalnum() for c in text)
        with self._lock:
            if run != self._run:
                return
            if words:
                self._turns = [*self._turns, {"role": "user", "content": text}][-KEPT_TURNS:]
                self._options = []
            self._state = "thinking" if words else "listening"
        if not words:
            self._let_go()
        self._changed()
        if words:
            self._note("heard", text=text, by="microphone", seconds=round(len(sound) / rate, 2),
                       took=round(time.monotonic() - began, 2))
            self._reply(run)

    def _reply(self, run: int, may_dance: bool = True) -> None:
        with self._lock:
            turns = list(self._turns)
        began = time.monotonic()
        picture = self._look()
        say, gestures, options, *more = self._services()[1].answer(
            self._instructions, turns, self._known, picture)
        show = more[0] if more and may_dance and more[0] in self._shows else ""
        # The picture itself is not kept, only that the model was shown one.
        self._note("answered", text=say, gestures=gestures, options=options, show=show,
                   saw_picture=picture is not None, took=round(time.monotonic() - began, 2))
        self._say(run, say, gestures, options, show)

    def _say(self, run: int, text: str, gestures: list[str] | None, options: list[str],
             show: str = "") -> None:
        with self._lock:
            if run != self._run:
                return
            self._state, self._options = "speaking", options
        self._changed()
        # Reachy keeps leaning in while the voice is made. `_noticed` lets go as it starts to speak.
        self._director.say(text, gestures=gestures, source="conversation")
        while self._performer.busy() and run == self._run:
            time.sleep(0.05)
        if show in self._shows:
            self._dance(run, show)
            return
        with self._lock:
            if run != self._run:
                return
            self._state = "listening"
        self._changed()

    def _dance(self, run: int, show: str) -> None:
        """The dance Reachy was asked for, and a word from Reachy when it is over."""
        with self._lock:
            if run != self._run:
                return
            self._state, self._options = "dancing", []
        self._changed()
        self._director.dance(show, self._shows[show], self._catalog.sound(show))
        # Ends by itself, or when somebody stops the dance. Stop pauses the conversation instead.
        while self._performer.busy() and run == self._run:
            time.sleep(0.05)
        with self._lock:
            if run != self._run:
                return
            self._turns = [*self._turns, {"role": "user", "content": DANCED}][-KEPT_TURNS:]
            self._state = "thinking"
        self._changed()
        # Never straight into another dance.
        self._reply(run, may_dance=False)

    def _fail(self, run: int, message: str) -> None:
        with self._lock:
            if run != self._run:
                return
            self._run += 1
            self._state, self.problem = "paused", f"{message} The conversation is paused."
        self._let_go()
        self._note("problem", message=message)
        self._changed()

    def _known(self, movement: str) -> bool:
        return self._catalog.get(movement) is not None

    def _services(self) -> tuple[Any, Any]:
        if self._given:
            return self._hearing, self._mind
        key = self._key()
        if not key:
            raise VoiceError(NO_KEY, "NO_KEY")
        if key != self._made_for:
            self._hearing, self._mind, self._made_for = Hearing(key), Mind(key), key
        return self._hearing, self._mind

    def _changed(self) -> None:
        for listener in self._listeners:
            try:
                listener()
            except Exception:
                log.exception("A listener failed")


def _wav(sound: Any, rate: int) -> bytes:
    """A WAV of the sound, made louder if it is faint so that the words can be made out."""
    sound = np.asarray(sound, np.float32)
    peak = float(np.abs(sound).max()) if len(sound) else 0.0
    if 0 < peak < 0.5:
        sound = sound * min(0.5 / peak, 200.0)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
    return out.getvalue()
