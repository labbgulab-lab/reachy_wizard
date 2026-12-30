import os
import threading
import time

import pytest

from reachy_wizard.director import Director
from reachy_wizard.store import Store, StoreError, VoiceChoice
from reachy_wizard.voices import VoiceError
from tests.test_voices import make_wav


class FakeVoice:
    id = "gemini"
    label = "Gemini"

    def __init__(self):
        self.said, self.error, self.gate = [], None, None

    def voices(self):
        return [{"id": "Kore", "name": "Kore"}, {"id": "Puck", "name": "Puck"}]

    def speak(self, text, voice):
        self.said.append((text, voice))
        if self.gate:
            assert self.gate.wait(5)
        if self.error:
            raise self.error
        return make_wav()


class FakePicker:
    def __init__(self):
        self.answer, self.gate, self.asked = ["emotion:a"], None, []

    def pick(self, text):
        self.asked.append(text)
        if self.gate:
            self.gate.wait(5)
        return list(self.answer)


class FakePerformer:
    def __init__(self):
        self.played, self.stops = [], 0

    def perform(self, text, wav, gestures, sentence_id=None, dance=False):
        if wav is not None:
            assert wav.exists()
        self.played.append((text, wav, gestures, sentence_id))
        self.danced = dance

    def stop(self):
        self.stops += 1


class Rig:
    def __init__(self, home, **kw):
        self.store, self.voice = Store(home), FakeVoice()
        self.picker, self.performer = FakePicker(), FakePerformer()
        self.services = {"gemini": self.voice}
        self.d = Director(self.store, lambda: self.services, self.picker, self.performer, **kw)
        self.section = self.store.sections()[0].id

    def only(self):
        return self.store.sections()[0].sentences[0]


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.d.close()


def until(check, timeout=3):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "never happened"
        time.sleep(0.005)


OFFLINE = VoiceError("Can't reach Gemini.", "OFFLINE")


def test_say_speaks_with_the_chosen_gesture_and_saves_nothing(rig):
    rig.picker.gate = None
    rig.d.prepare("שלום")
    until(lambda: rig.picker.asked and rig.voice.said)
    time.sleep(0.05)
    rig.d.say("שלום")
    text, wav, gestures, sid = rig.performer.played[0]
    assert (text, gestures, sid) == ("שלום", ["emotion:a"], None)
    assert rig.store.sections()[0].sentences == []


def test_prepare_then_say_records_once(rig):
    rig.voice.gate = threading.Event()
    rig.d.prepare("שלום")
    until(lambda: rig.voice.said)
    t = threading.Thread(target=rig.d.say, args=("שלום",))
    t.start()
    time.sleep(0.05)
    rig.voice.gate.set()
    t.join(3)
    assert rig.voice.said == [("שלום", "Kore")]
    assert len(rig.performer.played) == 1


def test_a_slow_gesture_choice_does_not_hold_up_speech(rig):
    rig.picker.gate = threading.Event()
    t0 = time.monotonic()
    rig.d.say("שלום")
    assert time.monotonic() - t0 < 1
    assert rig.performer.played[0][2] == []
    rig.picker.gate.set()


def test_stop_while_recording_means_nothing_plays(rig):
    rig.voice.gate = threading.Event()
    t = threading.Thread(target=rig.d.say, args=("שלום",))
    t.start()
    until(lambda: rig.voice.said)
    rig.d.stop()
    rig.voice.gate.set()
    t.join(3)
    assert rig.performer.played == [] and rig.performer.stops == 1


def test_a_newer_press_beats_a_sentence_still_recording(rig):
    s = rig.d.save(rig.section, "ישן")
    rig.voice.gate = threading.Event()
    t = threading.Thread(target=rig.d.say, args=("חדש",))
    t.start()
    until(lambda: len(rig.voice.said) == 2)
    rig.d.play(s.id)
    rig.voice.gate.set()
    t.join(3)
    assert [p[0] for p in rig.performer.played] == ["ישן"]


def test_saved_sentences_play_offline_and_new_ones_explain(rig):
    s = rig.d.save(rig.section, "שלום")
    rig.voice.error = OFFLINE
    rig.d.play(s.id)
    assert rig.performer.played[-1][3] == s.id
    with pytest.raises(VoiceError) as e:
        rig.d.say("חדש")
    assert e.value.code == "OFFLINE"


def test_a_failed_recording_is_tried_again_next_time(rig):
    rig.voice.error = OFFLINE
    with pytest.raises(VoiceError):
        rig.d.say("שלום")
    rig.voice.error = None
    rig.d.say("שלום")
    assert len(rig.performer.played) == 1


def test_save_that_cannot_record_saves_nothing(rig):
    rig.voice.error = OFFLINE
    with pytest.raises(VoiceError):
        rig.d.save(rig.section, "שלום")
    assert rig.store.sections()[0].sentences == []


def test_saved_sentence_replays_the_same_after_a_restart(tmp_path):
    a = Rig(tmp_path)
    s = a.d.save(a.section, "שלום")
    a.d.close()
    b = Rig(tmp_path)
    b.voice.error = OFFLINE
    b.d.play(s.id)
    text, wav, gestures, sid = b.performer.played[0]
    assert (text, gestures, sid) == ("שלום", ["emotion:a"], s.id)
    b.d.close()


def test_editing_the_text_records_again_and_rechooses_the_gesture(rig):
    s = rig.d.save(rig.section, "שלום")
    rig.picker.answer = ["emotion:b"]
    new = rig.d.edit(s.id, text="להתראות")
    assert new.audio != s.audio and new.gestures == ["emotion:b"]
    assert rig.voice.said[-1] == ("להתראות", "Kore")


def test_a_failed_edit_leaves_the_sentence_as_it_was(rig):
    s = rig.d.save(rig.section, "שלום")
    rig.voice.error = OFFLINE
    with pytest.raises(VoiceError):
        rig.d.edit(s.id, text="להתראות")
    assert rig.only() == s


def test_a_gesture_chosen_by_hand_survives_a_text_change(rig):
    s = rig.d.save(rig.section, "שלום")
    rig.d.edit(s.id, gestures=["dance:x"])
    new = rig.d.edit(s.id, text="להתראות")
    assert new.gestures == ["dance:x"] and new.gesture_locked


def test_sway_only_can_be_chosen_and_automatic_restored(rig):
    s = rig.d.save(rig.section, "שלום")
    assert rig.d.edit(s.id, gestures=[]).gestures == []
    back = rig.d.edit(s.id, gestures=None)
    assert back.gestures == ["emotion:a"] and not back.gesture_locked


def test_a_sentence_can_have_its_own_voice(rig):
    s = rig.d.save(rig.section, "שלום", VoiceChoice("gemini", "Puck"))
    assert rig.voice.said == [("שלום", "Puck")] and s.voice.voice == "Puck"


def test_a_missing_recording_is_made_again(rig, tmp_path):
    s = rig.d.save(rig.section, "שלום")
    (tmp_path / "audio" / s.audio).unlink()
    rig.d.play(s.id)
    assert len(rig.voice.said) == 2 and rig.performer.played


def test_no_key_and_removed_service_are_explained(rig):
    rig.services = {}
    with pytest.raises(VoiceError) as e:
        rig.d.say("שלום")
    assert e.value.code == "NO_KEY"
    with pytest.raises(VoiceError) as e:
        rig.d.say("שלום", VoiceChoice("elevenlabs", "x"))
    assert e.value.code == "NO_KEY"


def test_empty_text_is_refused(rig):
    with pytest.raises(StoreError):
        rig.d.say("  ")


def test_old_unsaved_clips_are_removed_but_saved_ones_kept(tmp_path):
    r = Rig(tmp_path, keep_clips=3)
    s = r.d.save(r.section, "שמור")
    for i in range(6):
        r.d.say(f"line {i}")
    clips = {p.name for p in (tmp_path / "audio").glob("*.wav")}
    assert s.audio in clips and len(clips) == 4
    r.d.close()


def test_changing_the_default_voice_rerecords_only_sentences_that_follow_it(rig):
    follows = rig.d.save(rig.section, "אחד")
    own = rig.d.save(rig.section, "שתיים", VoiceChoice("gemini", "Kore"))
    rig.d.set_default_voice(VoiceChoice("gemini", "Puck"))
    until(lambda: rig.store.sentence(follows.id).audio != follows.audio)
    assert ("אחד", "Puck") in rig.voice.said
    assert rig.store.sentence(own.id).audio == own.audio


def test_a_failed_voice_change_keeps_old_recordings_and_says_so(rig):
    s = rig.d.save(rig.section, "אחד")
    rig.voice.error = OFFLINE
    rig.d.set_default_voice(VoiceChoice("gemini", "Puck"))
    until(lambda: rig.d.notice)
    assert rig.store.sentence(s.id).audio == s.audio
    rig.d.play(s.id)
    assert rig.performer.played


def test_preview_moves_without_speech(rig):
    rig.d.preview(["emotion:a"])
    assert rig.performer.played[0][1:3] == (None, ["emotion:a"])


def test_a_damaged_recording_is_made_again(rig, tmp_path):
    s = rig.d.save(rig.section, "שלום")
    clip = tmp_path / "audio" / s.audio
    for damage in (b"", b"RIFF"):
        clip.write_bytes(damage)
        before = len(rig.voice.said)
        rig.d.play(s.id)
        assert len(rig.voice.said) == before + 1 and clip.stat().st_size > 44


def test_a_recording_is_safely_on_disk_before_it_is_listed(rig, monkeypatch):
    rig.d.say("first, which also saves the default voice")
    synced = []
    real = os.fsync
    monkeypatch.setattr("reachy_wizard.director.os.fsync", lambda f: (synced.append(f), real(f)))
    rig.d.say("שלום")
    assert synced


def test_answers_in_a_conversation_can_use_the_quicker_voice(tmp_path):
    from reachy_wizard.store import VoiceChoice

    r = Rig(tmp_path)
    usual, quick = FakeVoice(), FakeVoice()
    r.services.update({"elevenlabs": usual, "elevenlabs_quick": quick})
    r.d.set_default_voice(VoiceChoice("elevenlabs", "v1"))
    assert r.d.can_be_quick() and r.d.quick is False
    r.d.say("לאט", gestures=[], source="conversation")
    r.d.use_quick_voice(True)
    r.d.say("מהר", gestures=[], source="conversation")
    r.d.say("מוקלד", gestures=[])
    assert [t for t, _ in usual.said] == ["לאט", "מוקלד"] and quick.said == [("מהר", "v1")]
    assert r.store.settings()["quick"] is True
    # Another service's voice has no quicker twin, so it is used as it is.
    r.d.set_default_voice(VoiceChoice("gemini", "Kore"))
    assert not r.d.can_be_quick()
    r.d.say("ג'מיני", gestures=[], source="conversation")
    assert r.voice.said[-1] == ("ג'מיני", "Kore")
    r.d.close()


def test_a_sentence_can_leave_reachy_in_hiding_until_the_next(rig):
    from reachy_wizard.gestures import HIDE
    from reachy_wizard.performer import HIDING
    leans = []
    rig.performer.lean = lambda pose=None, seconds=0.9: leans.append(pose)
    hiding = rig.d.save(rig.section, "איפה ריצ'י?")
    rig.d.edit(hiding.id, gestures=[HIDE])
    rig.d.play(hiding.id)
    # Said from hiding, with no movement of its own.
    assert leans == [HIDING] and rig.d.hidden
    assert rig.performer.played[-1][2] == []
    rig.d.play(hiding.id)
    assert leans == [HIDING, HIDING]
    rig.d.say("קוקו!", gestures=["emotion:a"])
    assert leans == [HIDING, HIDING, None] and not rig.d.hidden
    assert rig.performer.played[-1][2] == ["emotion:a"]
    rig.d.say("עוד פעם?", gestures=[])
    assert len(leans) == 3
    # Stop and a dance also bring it out.
    rig.d.play(hiding.id)
    rig.d.stop()
    rig.d.play(hiding.id)
    rig.d.dance("dance:nod", "Nod")
    assert leans[3:] == [HIDING, None, HIDING, None]
