import os
import threading

import pytest

from reachy_wizard.store import Store, StoreError, VoiceChoice


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path)


def names(store):
    return [s.name for s in store.sections()]


def test_new_store_has_the_three_starting_sections(store):
    assert names(store) == ["Opening", "Questions", "Closing"]


def test_text_survives_a_reload_exactly_as_typed(tmp_path):
    text = "ריצ'י אמר \"שלום\" <b>"
    first = Store(tmp_path)
    first.add_sentence(first.sections()[0].id, text)
    assert Store(tmp_path).sections()[0].sentences[0].text == text


def test_section_changes_survive_a_reload(tmp_path):
    s = Store(tmp_path)
    jokes = s.add_section("Jokes")
    s.rename_section(jokes.id, "בדיחות")
    s.move_section(jokes.id, 0)
    s.delete_section(s.sections()[1].id)
    assert names(Store(tmp_path)) == ["בדיחות", "Questions", "Closing"]


def test_moving_a_sentence_survives_a_reload(tmp_path):
    s = Store(tmp_path)
    opening, questions, _ = s.sections()
    a = s.add_sentence(opening.id, "א")
    b = s.add_sentence(questions.id, "ב")
    s.move_sentence(a.id, questions.id, 0)
    again = Store(tmp_path).sections()
    assert again[0].sentences == []
    assert [x.id for x in again[1].sentences] == [a.id, b.id]


def test_update_and_delete_a_sentence(tmp_path):
    s = Store(tmp_path)
    x = s.add_sentence(s.sections()[0].id, "א")
    s.update_sentence(x.id, gestures=["emotion:cheerful1"], gesture_locked=True,
                      voice=VoiceChoice("gemini", "Kore"))
    again = Store(tmp_path)
    got = again.sentence(x.id)
    assert (got.gesture, got.gesture_locked) == ("emotion:cheerful1", True)
    assert got.voice == VoiceChoice("gemini", "Kore")
    again.delete_sentence(x.id)
    with pytest.raises(StoreError):
        again.sentence(x.id)


@pytest.mark.parametrize("text", ["", "   ", "א" * 601])
def test_bad_sentence_text_is_refused(store, text):
    with pytest.raises(StoreError):
        store.add_sentence(store.sections()[0].id, text)


def test_the_longest_allowed_sentence_is_accepted(store):
    assert len(store.add_sentence(store.sections()[0].id, "א" * 600).text) == 600


def test_bad_section_names_and_unknown_ids_are_refused(store):
    with pytest.raises(StoreError):
        store.add_section("  ")
    with pytest.raises(StoreError):
        store.rename_section("nope", "x")
    with pytest.raises(StoreError):
        store.add_sentence("nope", "x")


def test_an_interrupted_save_leaves_the_old_file_readable(tmp_path, monkeypatch):
    s = Store(tmp_path)
    s.add_section("Kept")

    def boom(*a):
        raise OSError("power cut")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.add_section("Lost")
    assert "Lost" not in names(s)
    monkeypatch.undo()
    assert names(Store(tmp_path))[-1] == "Kept"


def test_a_damaged_file_is_kept_aside_not_overwritten(tmp_path):
    (tmp_path / "sentences.json").write_text("{broken", encoding="utf-8")
    s = Store(tmp_path)
    assert names(s) == ["Opening", "Questions", "Closing"]
    kept = list(tmp_path.glob("sentences.damaged-*.json"))
    assert [k.read_text(encoding="utf-8") for k in kept] == ["{broken"]


def test_saves_from_many_threads_all_land(tmp_path):
    s = Store(tmp_path)
    sid = s.sections()[0].id
    ts = [threading.Thread(target=s.add_sentence, args=(sid, f"line {i}"))
          for i in range(20)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(Store(tmp_path).sections()[0].sentences) == 20


def test_changing_a_returned_section_does_not_change_the_store(store):
    store.sections()[0].name = "hacked"
    assert names(store)[0] == "Opening"


def test_settings_survive_a_reload(tmp_path):
    s = Store(tmp_path)
    s.update_settings(voice={"provider": "gemini", "voice": "Kore"})
    assert Store(tmp_path).settings()["voice"] == {"provider": "gemini", "voice": "Kore"}
