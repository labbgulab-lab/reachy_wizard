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
