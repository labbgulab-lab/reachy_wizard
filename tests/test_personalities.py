import pytest

from reachy_wizard.personalities import Personalities
from reachy_wizard.store import StoreError


def test_personalities_are_kept_between_runs(tmp_path):
    made = Personalities(tmp_path).add("  חבר   למשחק ", " משחקים בכדור דמיוני. ", "היי!")
    (found,) = Personalities(tmp_path).all()
    assert found == made
    assert (found.name, found.instructions, found.opening) == (
        "חבר למשחק", "משחקים בכדור דמיוני.", "היי!")


def test_changing_and_deleting(tmp_path):
    people = Personalities(tmp_path)
    a, b = people.add("א", "ראשון"), people.add("ב", "שני", "פתיחה")
    people.update(b.id, opening="", name="ג")
    assert people.get(b.id).name == "ג" and people.get(b.id).opening == ""
    assert people.get(b.id).instructions == "שני" and people.get(b.id).movement == ""
    assert people.update(b.id, movement=" emotion:cheerful1 ").movement == "emotion:cheerful1"
    assert Personalities(tmp_path).get(b.id).movement == "emotion:cheerful1"
    people.delete(a.id)
    assert [p.id for p in Personalities(tmp_path).all()] == [b.id]
    with pytest.raises(StoreError, match="no longer exists"):
        people.get(a.id)


def test_what_can_not_be_used_is_refused(tmp_path):
    people = Personalities(tmp_path)
    for name, instructions, opening in [("", "x", ""), ("x", "  ", ""), ("x" * 41, "x", ""),
                                        ("x", "x" * 8001, ""), ("x", "x", "x" * 601)]:
        with pytest.raises(StoreError):
            people.add(name, instructions, opening)
    assert people.all() == []


def test_a_damaged_file_is_set_aside(tmp_path):
    (tmp_path / "personalities.json").write_text("{not json", encoding="utf-8")
    people = Personalities(tmp_path)
    assert people.all() == []
    assert list(tmp_path.glob("personalities.damaged-*.json"))
    people.add("א", "ב")
    assert len(Personalities(tmp_path).all()) == 1
