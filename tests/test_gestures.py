import json

import httpx
import pytest

from reachy_wizard.gestures import Catalog, GesturePicker


class FakeMove:
    duration = 2.0

    def __init__(self, description):
        self.description = description


class FakeLibrary:
    def __init__(self, moves):
        self.moves = moves

    def list_moves(self):
        return list(self.moves)

    def get(self, name):
        return FakeMove(self.moves[name])


@pytest.fixture
def catalog():
    return Catalog(
        emotions=FakeLibrary({"cheerful1": "When you are happy.", "curious1": "Asking.",
                              "go_away1": "Leave.", "sleep1": "Sleeping.",
                              "toc-toc-toc": "Knocking."}),
        dances=FakeLibrary({"simple_nod": "A nod."}),
    )


def picker(catalog, reply, key="k"):
    def handler(req):
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, httpx.Response):
            return reply
        return httpx.Response(200, json={"candidates": [
            {"content": {"parts": [{"text": reply}]}}]})

    return GesturePicker(key, catalog, httpx.Client(transport=httpx.MockTransport(handler)))


def test_catalog_lists_readable_names(catalog):
    assert {"id": "emotion:go_away1", "label": "Go away 1", "kind": "emotion"} in catalog.names()
    assert {"id": "dance:simple_nod", "label": "Simple nod", "kind": "dance"} in catalog.names()


def test_catalog_leaves_out_moves_that_are_not_gestures(catalog):
    ids = [n["id"] for n in catalog.names()]
    assert "emotion:sleep1" not in ids
    assert "emotion:toc-toc-toc" not in ids


def test_catalog_returns_a_move_and_none_for_an_unknown_one(catalog):
    assert catalog.get("emotion:cheerful1").description == "When you are happy."
    assert catalog.get("emotion:nope") is None
    assert catalog.get("garbage") is None
    assert catalog.get("emotion:sleep1") is None


def test_a_valid_choice_is_returned(catalog):
    p = picker(catalog, '["emotion:curious1"]')
    assert p.pick("מה שלומכם?") == ["emotion:curious1"]


def test_a_choice_wrapped_in_a_code_block_is_understood(catalog):
    p = picker(catalog, '```json\n["emotion:curious1"]\n```')
    assert p.pick("מה שלומכם?") == ["emotion:curious1"]


@pytest.mark.parametrize("reply", [
    '["emotion:backflip"]', "[]", "sure! cheerful", '{"a": 1}', "[1, null]",
    httpx.Response(500), httpx.ReadTimeout("slow"), httpx.ConnectError("offline"),
])
def test_anything_unusable_means_no_gesture(catalog, reply):
    assert picker(catalog, reply).pick("שלום") == []


def test_without_a_key_nothing_is_requested(catalog):
    assert picker(catalog, AssertionError("must not call"), key=None).pick("שלום") == []


def test_short_sentences_get_one_gesture_and_long_ones_two(catalog):
    p = picker(catalog, json.dumps(["emotion:cheerful1", "emotion:curious1", "dance:simple_nod"]))
    assert p.pick("א" * 120) == ["emotion:cheerful1"]
    assert p.pick("א" * 121) == ["emotion:cheerful1", "emotion:curious1"]


def test_the_model_is_shown_the_sentence_and_the_choices(catalog):
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["body"] = req.content.decode()
        return httpx.Response(200, json={"candidates": []})

    GesturePicker("k", catalog, httpx.Client(transport=httpx.MockTransport(handler))).pick("Hello!")
    assert "gemini-3.5-flash-lite" in seen["url"]
    assert "Hello!" in seen["body"] and "emotion:cheerful1" in seen["body"]


def test_a_key_added_later_is_used(catalog):
    keys = [None]
    p = picker(catalog, '["emotion:curious1"]', key=lambda: keys[0])
    assert p.pick("א") == []
    keys[0] = "k"
    assert p.pick("א") == ["emotion:curious1"]


def test_an_empty_catalog_still_works():
    empty = Catalog.empty()
    assert empty.names() == [] and empty.get("emotion:cheerful1") is None


class FakeSong(FakeMove):
    def __init__(self, description, sound_path):
        super().__init__(description)
        self.sound_path = sound_path


class FakeSongs(FakeLibrary):
    def get(self, name):
        return FakeSong("", self.moves[name])


def test_dances_with_music_are_listed_apart_and_never_offered_for_a_sentence(tmp_path):
    with_songs = Catalog(FakeLibrary({"cheerful1": "Happy."}), FakeLibrary({"simple_nod": "A nod."}),
                         FakeSongs({"feel-the-magic-in-the-air": tmp_path / "magic.ogg"}))
    assert {"id": "song:feel-the-magic-in-the-air", "label": "Feel the magic in the air",
            "kind": "song"} in with_songs.names()
    assert with_songs.sound("song:feel-the-magic-in-the-air") == tmp_path / "magic.ogg"
    assert with_songs.sound("dance:simple_nod") is None and with_songs.sound("song:none") is None
    assert "song:" not in with_songs.menu() and "dance:simple_nod" in with_songs.menu()


def test_without_the_dances_with_music_the_rest_is_there(catalog):
    assert {g["kind"] for g in catalog.names()} == {"emotion", "dance"}


def test_dances_recorded_on_this_robot_are_found_with_their_sound(tmp_path):
    from reachy_wizard.gestures import OwnMoves

    data = tmp_path / "local_dataset" / "data"
    data.mkdir(parents=True)
    move = {"description": "Ours", "time": [0.0, 0.5],
            "set_target_data": [{"head": [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
                                 "antennas": [0, 0], "body_yaw": 0.0, "check_collision": False}] * 2}
    (data / "uga-uga.json").write_text(json.dumps(move), encoding="utf-8")
    (data / "uga-uga.wav").write_bytes(b"sound")
    (data / "quiet-one.json").write_text(json.dumps(move), encoding="utf-8")
    # Sound recorded on its own, and a file that is no movement at all, are no dances.
    (data / "only-sound.json").write_text(json.dumps(
        {"time": [0.0, 0.5, 1.0], "set_target_data": [], "audio_only": True}), "utf-8")
    (data / "only-sound.wav").write_bytes(b"sound")
    (data / "broken.json").write_text("{", encoding="utf-8")
    own = OwnMoves(tmp_path)
    assert own.list_moves() == ["quiet-one", "uga-uga"]
    assert own.get("uga-uga").sound_path == data / "uga-uga.wav"
    assert own.get("quiet-one").sound_path is None and own.get("uga-uga").duration == 0.5

    catalog = Catalog(FakeLibrary({"cheerful1": "Happy."}), FakeLibrary({}), None, own)
    assert {"id": "own:uga-uga", "label": "Uga uga", "kind": "own"} in catalog.names()
    assert catalog.sound("own:uga-uga") == data / "uga-uga.wav"
    assert "own:" not in catalog.menu()
    assert catalog.whole_dances() == [("own:quiet-one", "Quiet one", 0.5), ("own:uga-uga", "Uga uga", 0.5)]
    # A text file beside a dance gives it its real name.
    (data / "uga-uga.txt").write_text("עוגה עוגה\nשיר ילדים", encoding="utf-8")
    assert {"id": "own:uga-uga", "label": "עוגה עוגה", "kind": "own"} in catalog.names()
    assert catalog.whole_dances()[1] == ("own:uga-uga", "עוגה עוגה", 0.5)
    assert OwnMoves(tmp_path / "nothing here").list_moves() == []
