import json
import random
import threading
import time

import httpx
import numpy as np
import pytest

from reachy_wizard.gestures import Catalog
from reachy_wizard.personalities import Personalities
from reachy_wizard.store import StoreError
from reachy_wizard.performer import REST
from reachy_wizard.talk import (
    DANCED,
    NO_KEY, OPEN, SILENCE, Conversation, Hearing, Mind, Segmenter, listening_pose,
)
from reachy_wizard.voices import VoiceError
from tests.test_director import OFFLINE, Rig, until
from tests.test_gestures import FakeLibrary
from tests.test_voices import KEY, client

RATE = 16000


def sound(seconds, level, rate=RATE):
    t = np.arange(int(rate * seconds)) / rate
    return (level * np.sqrt(2) * np.sin(2 * np.pi * 300 * t)).astype(np.float32)


def feed(segmenter, *pieces):
    stream = np.concatenate(pieces)
    found = []
    for at in range(0, len(stream), 512):  # the microphone hands over odd-sized pieces
        found += segmenter.feed(stream[at:at + 512])
    return found


def test_speech_between_silences_is_one_piece():
    (said,) = feed(Segmenter(RATE), sound(1, 0.001), sound(1.2, 0.1), sound(1.5, 0.001))
    assert 1.4 < len(said) / RATE < 2.0  # the words, a little before and a little after


def test_two_sentences_with_a_breath_between_stay_together():
    found = feed(Segmenter(RATE), sound(0.5, 0.001), sound(1, 0.1), sound(0.4, 0.001),
                 sound(1, 0.1), sound(1.5, 0.001))
    assert len(found) == 1


def test_speech_as_faint_as_reachys_microphone_gives_it_is_found():
    (said,) = feed(Segmenter(RATE), sound(2, 0.0001), sound(1.5, 0.0025), sound(1.5, 0.00012))
    assert 1.5 < len(said) / RATE < 2.4
    assert feed(Segmenter(RATE), sound(5, 0.00015)) == []


def test_faint_sound_is_made_louder_before_it_is_sent():
    import io
    import wave

    from reachy_wizard.talk import _wav

    def peak(data):
        with wave.open(io.BytesIO(data)) as w:
            return np.abs(np.frombuffer(w.readframes(w.getnframes()), "<i2")).max() / 32768

    assert 0.45 < peak(_wav(sound(0.5, 0.002), RATE)) < 0.55
    assert 0.65 < peak(_wav(sound(0.5, 0.5), RATE)) < 0.75  # loud enough is left alone
    assert peak(_wav(np.zeros(800, np.float32), RATE)) == 0


def test_a_click_is_not_speech():
    assert feed(Segmenter(RATE), sound(1, 0.001), sound(0.1, 0.3), sound(2, 0.001)) == []


def test_a_noisy_room_is_got_used_to_and_speech_is_still_found():
    segmenter = Segmenter(RATE, longest=5)
    assert len(feed(segmenter, sound(30, 0.05))) <= 1
    (said,) = feed(segmenter, sound(1, 0.4), sound(1.5, 0.05))
    assert len(said) / RATE > 1


class FakeEars:
    def __init__(self, heard, deaf, speaking):
        self.heard, self.deaf, self.speaking, self.on = heard, deaf, speaking, False

    def start(self):
        self.on = True

    def stop(self):
        self.on = False


class FakeHearing:
    def __init__(self):
        self.next, self.error = "אני אוהב כדור", None

    def words(self, sound, rate):
        if self.error:
            raise self.error
        return self.next


class FakeMind:
    model = "fake"

    def __init__(self):
        self.asked, self.pictures, self.gate, self.error = [], [], None, None
        self.reply = ("איזה כיף!", ["emotion:cheerful1"], ["כן", "לא"])

    def answer(self, instructions, turns, known, picture=None):
        self.asked.append((instructions, list(turns)))
        self.pictures.append(picture)
        if self.gate:
            assert self.gate.wait(5)
        if self.error:
            raise self.error
        return self.reply


class TalkRig(Rig):
    def __init__(self, home, key=None):
        super().__init__(home)
        self.busy, self.leans = False, []
        self.performer.busy = lambda: self.busy
        self.performer.lean = lambda pose=None, seconds=0.9: self.leans.append(pose)
        self.people = Personalities(home)
        self.catalog = Catalog(FakeLibrary({"cheerful1": "Happy."}),
                               FakeLibrary({"nod": "Nod."}))
        self.hearing, self.mind, self.notes, self.ears = FakeHearing(), FakeMind(), [], []
        self.picture = b"\xff\xd8 a jpeg"
        given = {"eyes": lambda: self.picture}
        given |= {} if key else {"hearing": self.hearing, "mind": self.mind}
        self.talk = Conversation(self.d, self.performer, self.people, lambda: key, self.catalog,
                                 self.make_ears, lambda event, **f: self.notes.append((event, f)),
                                 **given)
        self.friend = self.people.add("חבר", "משחקים בכדור דמיוני.", "היי! רוצה לשחק?")
        self.free = self.people.add("חופשי", "מדברים על מה שבא.")

    def make_ears(self, heard, deaf, speaking):
        self.ears.append(FakeEars(heard, deaf, speaking))
        return self.ears[-1]

    def said(self):
        return [(text, gestures) for text, _, gestures, _ in self.performer.played]

    def leaning(self):
        return bool(self.leans) and self.leans[-1] is not None

    def state(self):
        return self.talk.status()["state"]

    def hear(self):
        self.ears[-1].heard(sound(1, 0.1), RATE)


@pytest.fixture
def rig(tmp_path):
    r = TalkRig(tmp_path)
    yield r
    r.talk.close()
    r.d.close()


def test_the_opening_sentence_is_said_word_for_word_and_then_reachy_listens(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    assert [text for text, _ in rig.said()] == ["היי! רוצה לשחק?"]
    assert rig.mind.asked == [] and rig.ears[-1].on
    assert rig.talk.status()["turns"] == [{"who": "reachy", "text": "היי! רוצה לשחק?"}]
    assert rig.notes[0][0] == "conversation_began" and rig.notes[0][1]["personality"] == "חבר"


def test_without_an_opening_sentence_the_model_opens(rig):
    rig.talk.start(rig.free.id)
    until(lambda: rig.state() == "listening")
    assert rig.said() == [("איזה כיף!", ["emotion:cheerful1"])]
    instructions, turns = rig.mind.asked[0]
    assert "מדברים על מה שבא." in instructions and "emotion:cheerful1: Happy." in instructions
    assert turns == []


def test_what_is_heard_is_answered_with_the_models_words_and_movement(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.hear()
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    assert rig.said()[1] == ("איזה כיף!", ["emotion:cheerful1"])
    assert rig.mind.asked[0][1] == [{"role": "assistant", "content": "היי! רוצה לשחק?"},
                                    {"role": "user", "content": "אני אוהב כדור"}]
    assert [t["who"] for t in rig.talk.status()["turns"]] == ["reachy", "person", "reachy"]
    heard = dict(rig.notes)["heard"]
    assert heard["text"] == "אני אוהב כדור" and heard["seconds"] == 1.0


def test_reachy_does_not_listen_while_it_speaks_or_just_after(rig):
    rig.busy = True
    rig.talk.start(rig.friend.id)
    until(lambda: rig.said())
    assert rig.state() == "speaking" and rig.ears[-1].deaf()
    rig.hear()
    assert rig.state() == "speaking"
    rig.busy = False
    until(lambda: rig.state() == "listening")
    assert rig.ears[-1].deaf()  # the room still rings with its voice
    until(lambda: not rig.ears[-1].deaf())


def test_sound_with_no_words_in_it_is_let_go(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.hearing.next = " ... "
    rig.hear()
    until(lambda: rig.state() == "listening")
    assert rig.mind.asked == [] and len(rig.said()) == 1


def test_pausing_drops_the_answer_that_was_on_its_way(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.mind.gate = threading.Event()
    rig.hear()
    until(lambda: rig.state() == "thinking")
    rig.talk.pause()
    rig.mind.gate.set()
    time.sleep(0.1)
    assert rig.state() == "paused" and len(rig.said()) == 1
    rig.hear()
    assert rig.state() == "paused"
    rig.talk.resume()
    rig.mind.gate = None
    rig.hear()
    until(lambda: len(rig.said()) == 2)
    # What was heard before the pause is still remembered.
    assert [t["role"] for t in rig.mind.asked[-1][1]] == ["assistant", "user", "user"]


def test_a_sentence_chosen_by_hand_joins_the_conversation_and_wins(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.mind.gate = threading.Event()
    rig.hear()
    until(lambda: rig.state() == "thinking")
    rig.d.say("בוא נשחק במשהו אחר")
    rig.mind.gate.set()
    time.sleep(0.1)
    assert [text for text, _ in rig.said()] == ["היי! רוצה לשחק?", "בוא נשחק במשהו אחר"]
    assert rig.state() == "listening"
    assert rig.talk.status()["turns"][-1] == {"who": "reachy", "text": "בוא נשחק במשהו אחר"}


def test_a_service_that_fails_pauses_the_conversation_and_says_why(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.mind.error = OFFLINE
    rig.hear()
    until(lambda: rig.state() == "paused")
    assert rig.talk.status()["problem"] == "Can't reach Gemini. The conversation is paused."
    rig.mind.error = None
    rig.talk.resume()
    assert rig.talk.status()["problem"] is None
    rig.hear()
    until(lambda: len(rig.said()) == 2)


def test_ending_stops_listening_and_a_new_start_forgets(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.hear()
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    rig.talk.end()
    assert rig.state() == "off" and not rig.ears[-1].on
    rig.d.say("שלום")
    assert len(rig.talk.status()["turns"]) == 3  # not part of a conversation any more
    rig.talk.start(rig.free.id)
    until(lambda: rig.state() == "listening")
    assert len(rig.talk.status()["turns"]) == 1 and len(rig.ears) == 2


def test_an_answer_can_be_pressed_instead_of_spoken(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    assert rig.talk.status()["options"] == []  # the opening sentence came with none
    rig.talk.tell(" כן ")
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    assert rig.mind.asked[0][1][-1] == {"role": "user", "content": "כן"}
    assert rig.talk.status()["options"] == ["כן", "לא"]
    assert ("heard", {"text": "כן", "by": "hand"}) in rig.notes
    rig.talk.tell(None)
    until(lambda: len(rig.said()) == 3)
    assert rig.mind.asked[1][1][-1] == {"role": "user", "content": SILENCE}
    assert rig.talk.status()["turns"][-2] == {"who": "person", "text": SILENCE}


def test_a_pressed_answer_wins_over_what_the_microphone_made_of_the_room(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.mind.gate = threading.Event()
    rig.hearing.next = "רעש"
    rig.hear()
    until(lambda: rig.state() == "thinking" and rig.mind.asked)
    rig.talk.tell("כדור")
    rig.mind.gate.set()
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    time.sleep(0.1)
    assert len(rig.said()) == 2
    assert rig.mind.asked[-1][1][-1] == {"role": "user", "content": "כדור"}


def test_with_the_microphone_off_only_pressed_answers_count(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    until(lambda: not rig.ears[-1].deaf())
    rig.talk.use_microphone(False)
    assert rig.ears[-1].deaf() and rig.talk.status()["microphone"] is False
    rig.hear()
    assert rig.state() == "listening"
    rig.talk.tell("כן")
    until(lambda: len(rig.said()) == 2)
    rig.talk.use_microphone(True)
    until(lambda: not rig.ears[-1].deaf())


def test_the_model_is_shown_what_reachy_sees_only_when_the_camera_is_switched_on(rig):
    assert rig.talk.status()["can_see"] and rig.talk.status()["camera"] is False
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.talk.tell("כן")
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    rig.talk.use_camera(True)
    rig.talk.tell("היי")
    until(lambda: len(rig.said()) == 3 and rig.state() == "listening")
    rig.picture = None  # a camera that gives nothing must not stop the conversation
    rig.talk.tell("שלום")
    until(lambda: len(rig.said()) == 4)
    assert rig.mind.pictures == [None, b"\xff\xd8 a jpeg", None]
    assert [f["saw_picture"] for e, f in rig.notes if e == "answered"] == [False, True, False]
    assert ("camera", {"on": True}) in rig.notes


def test_without_a_camera_there_is_nothing_to_switch_on(tmp_path):
    rig = TalkRig(tmp_path)
    rig.talk.close()
    blind = Conversation(rig.d, rig.performer, rig.people, lambda: None, rig.catalog, rig.make_ears,
                         hearing=rig.hearing, mind=rig.mind, seeing=True)
    blind.use_camera(True)
    assert blind.status()["can_see"] is False and blind.status()["camera"] is False
    blind.close()
    rig.d.close()


def test_the_picture_goes_with_the_last_thing_said():
    seen = {}
    mind = answer_with('{"say": "איזה חיוך!"}', seen)
    turns = [{"role": "assistant", "content": "היי"}, {"role": "user", "content": "שלום"}]
    mind.answer("הוראות", turns, lambda m: True, b"jpeg")
    assert seen["messages"][0]["content"].startswith("הוראות") and "camera" in seen["messages"][0]["content"]
    assert seen["messages"][1] == turns[0]
    assert seen["messages"][2] == {"role": "user", "content": [
        {"type": "text", "text": "שלום"},
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,anBlZw==", "detail": "low"}}]}
    assert turns[1] == {"role": "user", "content": "שלום"}  # what is remembered stays words only
    mind.answer("הוראות", turns, lambda m: True)
    assert seen["messages"] == [{"role": "system", "content": "הוראות"}, *turns]


def test_reachy_leans_in_while_somebody_speaks_and_until_it_answers(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    assert not rig.leaning()
    rig.mind.gate = threading.Event()
    rig.ears[0].speaking(True)
    assert rig.leaning()
    rig.hear()  # the ears hand over what was said, and then say that the speaking is over
    rig.ears[0].speaking(False)
    until(lambda: rig.state() == "thinking")
    assert rig.leaning() and len(rig.said()) == 1
    rig.mind.gate.set()
    until(lambda: len(rig.said()) == 2 and rig.state() == "listening")
    assert not rig.leaning()  # let go as Reachy starts to speak
    assert len(rig.performer.played) == 2  # leaning is no movement of its own


def test_a_noise_that_was_no_answer_lets_reachy_sit_back(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.ears[0].speaking(True)
    rig.ears[0].speaking(False)
    assert rig.leans[-2] is not None and not rig.leaning()
    rig.hearing.next = "..."  # sound with no words in it
    rig.ears[0].speaking(True)
    rig.hear()
    rig.ears[0].speaking(False)
    until(lambda: rig.state() == "listening" and not rig.leaning())


def test_a_pressed_answer_and_a_pause_move_reachy_too(rig):
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    rig.mind.gate = threading.Event()
    rig.talk.tell("כן")
    assert rig.leaning()
    rig.talk.pause()
    assert not rig.leaning()
    rig.mind.gate.set()


def test_no_two_leans_are_alike():
    chance = random.Random(3)
    poses = [listening_pose(chance, side) for side in (1, -1, 1, 1)]
    for head, antennas, body in poses:
        turned = np.degrees(np.arccos(np.clip((np.trace(head[:3, :3]) - 1) / 2, -1, 1)))
        assert 2 < turned < 10 and np.allclose(head[:3, 3], 0) and body == 0.0  # small, in place
        assert np.all(np.abs(antennas) >= np.abs(REST[1])) and np.all(np.abs(antennas) < 0.45)
    assert len({tuple(np.round(head, 4).ravel()) for head, _, _ in poses}) == 4
    rolls = [head[2, 1] for head, _, _ in poses]
    assert rolls[0] * rolls[1] < 0 and rolls[2] * rolls[3] > 0  # the side is the one asked for


def test_a_room_louder_than_expected_is_learned_within_seconds_not_taken_for_speech():
    chance = np.random.default_rng(1)
    def room(seconds):
        return chance.normal(0, 0.004, round(16000 * seconds)).astype(np.float32)
    def voice(seconds):
        # Words with short gaps between them, as loud as a person across a table.
        t = np.arange(round(16000 * seconds)) / 16000
        return (room(seconds) + 0.08 * np.sin(2 * np.pi * 220 * t) * (np.sin(2 * np.pi * 1.5 * t) > -0.6)
                ).astype(np.float32)
    s = Segmenter(16000)
    # A fan, an air conditioner, a busy corridor: eight times louder than the quietest room.
    assert s.feed(room(0.7)) == [] and s.speaking  # believed at first
    assert s.feed(room(0.6)) == [] and not s.speaking  # and then known for what it is
    assert s.feed(room(1.2)) == []
    said = s.feed(np.concatenate([room(0.5), voice(2.0), room(1.5)]))
    assert len(said) == 1 and 2.0 < len(said[0]) / 16000 < 3.2
    assert s.feed(room(3.0)) == []
    # Speech that starts in the very first moment is still heard whole.
    s = Segmenter(16000)
    said = s.feed(np.concatenate([room(0.2), voice(3.0), room(1.5)]))
    assert len(said) == 1 and 3.0 < len(said[0]) / 16000 < 4.2


def test_the_segmenter_knows_when_somebody_is_speaking():
    s = Segmenter(16000)
    quiet, loud = np.zeros(1600, np.float32), np.full(1600, 0.05, np.float32)
    s.feed(quiet)
    assert not s.speaking
    s.feed(loud)  # a tenth of a second could be a click
    assert not s.speaking
    s.feed(np.tile(loud, 4))
    assert s.speaking
    assert len(s.feed(np.tile(quiet, 10))) == 1 and not s.speaking


def test_the_opening_sentence_comes_with_its_own_movement(rig):
    rig.people.update(rig.friend.id, movement="emotion:cheerful1")
    rig.talk.start(rig.friend.id)
    until(lambda: rig.state() == "listening")
    assert rig.said() == [("היי! רוצה לשחק?", ["emotion:cheerful1"])] and rig.picker.asked == []
    rig.people.update(rig.friend.id, movement="emotion:gone")  # no longer in Reachy's list
    rig.talk.start(rig.friend.id)
    until(lambda: len(rig.said()) == 2)
    assert rig.picker.asked == ["היי! רוצה לשחק?"]


def test_an_answer_needs_a_conversation(rig):
    with pytest.raises(StoreError, match="Start a conversation first"):
        rig.talk.tell("כן")
    rig.talk.start(rig.friend.id)
    with pytest.raises(StoreError, match="Type a sentence first"):
        rig.talk.tell("  ")


def test_it_does_not_start_without_a_key(tmp_path):
    rig = TalkRig(tmp_path / "a")
    rig.talk.close()
    no_key = Conversation(rig.d, rig.performer, rig.people, lambda: None, rig.catalog, rig.make_ears)
    assert not no_key.ready()
    with pytest.raises(VoiceError, match="OPENAI_API_KEY") as e:
        no_key.start(rig.friend.id)
    assert str(e.value) == NO_KEY and no_key.status()["state"] == "off"
    no_key.close()
    rig.d.close()


def test_hearing_sends_the_sound_as_a_wav_in_hebrew():
    seen = {}

    def handler(req):
        seen["url"], seen["key"], seen["body"] = str(req.url), req.headers["Authorization"], req.content
        return httpx.Response(200, json={"text": " שלום ריצ'י \n"})

    assert Hearing(KEY, client(handler)).words(sound(0.5, 0.1), RATE) == "שלום ריצ'י"
    assert seen["url"] == "https://api.openai.com/v1/audio/transcriptions"
    assert seen["key"] == f"Bearer {KEY}"
    assert b"RIFF" in seen["body"] and b"gpt-transcribe" in seen["body"] and b"\r\nhe\r\n" in seen["body"]


def answer_with(content, seen=None):
    def handler(req):
        if seen is not None:
            seen.update(json.loads(req.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})
    return Mind(KEY, client(handler))


def test_the_mind_sends_the_conversation_and_reads_the_answer():
    seen = {}
    mind = answer_with('{"say": " איזה כיף! ", "movement": "emotion:cheerful1"}', seen)
    turns = [{"role": "assistant", "content": "היי"}, {"role": "user", "content": "שלום"}]
    assert mind.answer("הוראות", turns, lambda m: True) == ("איזה כיף!", ["emotion:cheerful1"], [], "")
    assert seen["messages"] == [{"role": "system", "content": "הוראות"}, *turns]
    assert seen["response_format"] == {"type": "json_object"}
    answer_with('{"say": "היי"}', seen).answer("הוראות", [], lambda m: True)
    assert seen["messages"][1] == {"role": "user", "content": OPEN}


def test_a_movement_reachy_does_not_have_is_left_out():
    known = lambda m: m == "emotion:cheerful1"  # noqa: E731
    assert answer_with('{"say": "היי", "movement": "emotion:made_up"}').answer("", [], known)[1] == []
    assert answer_with('{"say": "היי", "movement": ""}').answer("", [], known)[1] == []
    assert answer_with('{"say": "היי", "movement": null}').answer("", [], known)[1] == []


def test_the_likely_answers_are_kept_short_and_few():
    said = '{"say": "כדור או בלון?", "answers": ["כדור", " בלון ", "", 7, "א", "ב", "ג"]}'
    assert answer_with(said).answer("", [], lambda m: True)[2] == ["כדור", "בלון", "א", "ב"]
    assert answer_with('{"say": "היי", "answers": "כן"}').answer("", [], lambda m: True)[2] == []


@pytest.mark.parametrize("content", ["not json", '{"movement": "emotion:cheerful1"}', '{"say": "  "}', "[]"])
def test_an_answer_that_can_not_be_said_is_a_failure(content):
    with pytest.raises(VoiceError, match="OpenAI couldn't answer") as e:
        answer_with(content).answer("", [], lambda m: True)
    assert e.value.code == "FAILED"


def test_openai_problems_arrive_as_plain_messages():
    def refuse(req):
        return httpx.Response(401, json={"error": {"message": f"Incorrect API key {KEY}"}})

    with pytest.raises(VoiceError, match="OpenAI didn't accept the key") as e:
        Mind(KEY, client(refuse)).answer("", [], lambda m: True)
    assert KEY not in str(e.value)

    def offline(req):
        raise httpx.ConnectError("no route")

    with pytest.raises(VoiceError, match="Can't reach OpenAI"):
        Hearing(KEY, client(offline)).words(sound(0.3, 0.1), RATE)


def test_the_mind_passes_on_the_show_it_chose():
    said = '{"say": "יאללה!", "show": " own:uga-uga "}'
    assert answer_with(said).answer("", [], lambda m: True)[3] == "own:uga-uga"
    assert answer_with('{"say": "היי", "show": 7}').answer("", [], lambda m: True)[3] == ""


class Shows:
    """A catalog that also has dances with music."""

    def __init__(self, inner, music):
        self._inner, self._music = inner, music

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def whole_dances(self):
        return [("own:uga-uga", "Uga uga", 37.1), ("song:las-ketchup", "Las ketchup", 15.0)]

    def sound(self, gesture_id):
        return self._music if gesture_id == "own:uga-uga" else None


@pytest.fixture
def dancing(tmp_path):
    r = TalkRig(tmp_path)
    music = tmp_path / "uga.wav"
    music.write_bytes(b"song")
    r.talk._catalog = Shows(r.catalog, music)
    r.music = music
    yield r
    r.talk.close()
    r.d.close()


def test_the_model_is_told_which_dances_it_can_start(dancing):
    dancing.talk.start(dancing.friend.id)
    until(lambda: dancing.state() == "listening")
    dancing.talk.tell("תרקוד לי")
    until(lambda: dancing.mind.asked)
    instructions = dancing.mind.asked[-1][0]
    assert "own:uga-uga: Uga uga, 37 seconds" in instructions
    assert "song:las-ketchup: Las ketchup, 15 seconds" in instructions


def test_reachy_dances_when_asked_and_says_something_after(dancing):
    perform = dancing.performer.perform

    def performing(text, wav, gestures, sentence_id=None, dance=False):
        perform(text, wav, gestures, sentence_id, dance)
        dancing.busy = dance  # a dance lasts until the test ends it

    dancing.performer.perform = performing
    dancing.talk.start(dancing.friend.id)
    until(lambda: dancing.state() == "listening")
    dancing.mind.reply = ("יאללה, עוגה עוגה!", [], [], "own:uga-uga")
    dancing.talk.tell("עוגה עוגה")
    until(lambda: dancing.state() == "dancing")
    assert dancing.performer.played[-1] == ("Uga uga", dancing.music, ["own:uga-uga"], "own:uga-uga")
    assert dancing.performer.danced is True and dancing.talk._deaf()
    # What it says after the dance is no new dance, even if the model asks for one.
    dancing.mind.reply = ("איזה כיף היה!", [], ["עוד"], "own:uga-uga")
    dancing.busy = False
    until(lambda: dancing.said()[-1][0] == "איזה כיף היה!")
    until(lambda: dancing.state() == "listening")
    assert dancing.mind.asked[-1][1][-1] == {"role": "user", "content": DANCED}
    assert [p[0] for p in dancing.performer.played].count("Uga uga") == 1
    answered = [f for e, f in dancing.notes if e == "answered"]
    assert answered[-2]["show"] == "own:uga-uga" and answered[-1]["show"] == ""


def test_a_dance_that_is_not_on_the_list_is_not_started(dancing):
    dancing.talk.start(dancing.friend.id)
    until(lambda: dancing.state() == "listening")
    dancing.mind.reply = ("יאללה!", [], [], "song:made-up")
    dancing.talk.tell("תרקוד")
    until(lambda: dancing.said()[-1][0] == "יאללה!")
    until(lambda: dancing.state() == "listening")
    assert all(p[3] is None for p in dancing.performer.played)


def test_stop_during_a_dance_pauses_the_conversation(dancing):
    perform = dancing.performer.perform

    def performing(text, wav, gestures, sentence_id=None, dance=False):
        perform(text, wav, gestures, sentence_id, dance)
        dancing.busy = dance  # a dance lasts until the test ends it

    dancing.performer.perform = performing
    dancing.talk.start(dancing.friend.id)
    until(lambda: dancing.state() == "listening")
    dancing.mind.reply = ("יאללה!", [], [], "own:uga-uga")
    dancing.talk.tell("עוגה עוגה")
    until(lambda: dancing.state() == "dancing")
    asked = len(dancing.mind.asked)
    dancing.talk.pause()
    dancing.busy = False
    time.sleep(0.3)
    assert dancing.state() == "paused" and len(dancing.mind.asked) == asked


class FakeCompass:
    """Says where the voice is: degrees to the left of the head, or None for no voice."""

    def __init__(self):
        self.where = None

    def voice(self):
        return self.where


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def following(tmp_path):
    r = TalkRig(tmp_path)
    r.talk.close()
    r.compass, r.clock = FakeCompass(), Clock()
    r.talk = Conversation(r.d, r.performer, r.people, lambda: None, r.catalog, r.make_ears,
                          hearing=r.hearing, mind=r.mind, clock=r.clock)
    # The test takes each look itself, so no watcher runs beside it.
    r.talk._compass, r.talk._following = r.compass, True
    yield r
    r.talk.close()
    r.d.close()


def yaw(pose):
    turn = np.asarray(pose[0])
    return float(np.degrees(np.arctan2(turn[1, 0], turn[0, 0])))


def looks(rig, times, step=0.1):
    for _ in range(times):
        rig.clock.now += step
        rig.talk._follow()


def test_reachy_turns_to_the_voice_once_enough_readings_agree(following):
    r = following
    r.talk.start(r.friend.id)
    until(lambda: r.state() == "listening")
    r.ears[-1].speaking(True)
    leans = len(r.leans)
    r.compass.where = 30.0
    looks(r, 3)
    assert len(r.leans) == leans  # three readings are not yet enough
    looks(r, 1)
    assert len(r.leans) == leans + 1 and 23 <= yaw(r.leans[-1]) <= 37
    # The head is on its way: what is heard meanwhile is measured from nowhere certain.
    r.compass.where = -60.0
    looks(r, 5)
    assert len(r.leans) == leans + 1
    # Arrived. The voice is now straight ahead, so the head stays.
    r.clock.now += 1.0
    r.compass.where = 2.0
    looks(r, 6)
    assert len(r.leans) == leans + 1
    # The speaker walks to the other side: measured from where the head now points, and
    # believed once most of what was heard lately says so.
    r.compass.where = -50.0
    looks(r, 4)
    assert len(r.leans) == leans + 1
    looks(r, 8)
    assert len(r.leans) == leans + 2 and -27 <= yaw(r.leans[-1]) <= -13


def test_the_head_does_not_turn_further_than_it_should(following):
    r = following
    r.talk.start(r.friend.id)
    until(lambda: r.state() == "listening")
    r.ears[-1].speaking(True)
    r.compass.where = 85.0
    looks(r, 4)
    assert 33 <= yaw(r.leans[-1]) <= 47


def test_nothing_is_followed_without_somebody_speaking(following):
    r = following
    r.talk.start(r.friend.id)
    until(lambda: r.state() == "listening")
    leans = len(r.leans)
    r.compass.where = 30.0
    looks(r, 8)  # a voice in the room, but nobody Reachy is listening to
    assert len(r.leans) == leans
    r.ears[-1].speaking(True)
    r.compass.where = None
    looks(r, 8)  # leaning in, and no voice to place
    r.compass.where = 3.0
    looks(r, 8)  # a voice from straight ahead
    assert len(r.leans) == leans + 1
    r.talk.use_following(False)
    r.compass.where = 30.0
    looks(r, 8)
    assert len(r.leans) == leans + 1 and r.talk.status()["following"] is False


def test_reachy_faces_ahead_again_after_it_answers(following):
    r = following
    r.talk.start(r.friend.id)
    until(lambda: r.state() == "listening")
    r.ears[-1].speaking(True)
    r.compass.where = 30.0
    looks(r, 4)
    assert yaw(r.leans[-1]) > 20
    r.hear()
    until(lambda: r.said()[-1][0] == "איזה כיף!")
    until(lambda: r.state() == "listening")
    assert r.leans[-1] is None
    r.ears[-1].speaking(True)
    assert abs(yaw(r.leans[-1])) <= 6  # the next lean starts from straight ahead


def test_the_compass_reads_the_robots_own_direction():
    from reachy_wizard.compass import Compass
    answers = [httpx.Response(200, json={"angle": 1.0471975512, "speech_detected": True}),
               httpx.Response(200, json={"angle": 2.6179938780, "speech_detected": True}),
               httpx.Response(200, json={"angle": 1.0, "speech_detected": False}),
               httpx.Response(200, json=None), httpx.Response(404, json={"detail": "Not Found"})]
    def robot(handler):
        return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://robot")

    compass = Compass(robot(lambda req: answers.pop(0)))
    assert round(compass.voice()) == 30    # to the left
    assert round(compass.voice()) == -60   # to the right
    assert compass.voice() is None         # a sound that is no voice
    assert compass.voice() is None and compass.voice() is None  # no reading, and software without directions
    offline = Compass(robot(lambda req: (_ for _ in ()).throw(httpx.ConnectError("down"))))
    assert offline.voice() is None and offline.works(wait=0) is False
    old = Compass(robot(lambda req: httpx.Response(404, json={"detail": "Not Found"})))
    assert old.works(wait=0) is False


def test_the_compass_waits_for_the_robots_first_reading():
    """Reachy software 1.16 answers nothing the first time it is asked (seen on reachy6)."""
    from reachy_wizard.compass import Compass
    answers = [httpx.Response(200, json=None), httpx.Response(200, json=None),
               httpx.Response(200, json={"angle": 1.4, "speech_detected": False})]
    compass = Compass(httpx.Client(transport=httpx.MockTransport(lambda req: answers.pop(0)),
                                   base_url="http://robot"))
    assert compass.works(wait=0) is True and answers == []
