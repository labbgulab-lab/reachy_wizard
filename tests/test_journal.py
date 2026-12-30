import json

from reachy_wizard.journal import Journal
from tests.test_director import Rig


def lines(journal):
    files = sorted(journal.folder.glob("*.jsonl"))
    return [[json.loads(line) for line in f.read_text(encoding="utf-8").splitlines()] for f in files]


def test_nothing_is_written_until_something_happens(tmp_path):
    journal = Journal(tmp_path)
    assert journal.session()["file"] is None
    assert not journal.folder.exists()


def test_everything_reachy_is_made_to_do_is_written_down(tmp_path):
    rig, journal = Rig(tmp_path), Journal(tmp_path)
    rig.d.watch(journal.note)
    rig.d.say("שלום")
    saved = rig.d.save(rig.section, "מה שלומך?")
    rig.d.play(saved.id)
    rig.d.preview(["emotion:a"])
    rig.d.stop()
    journal.close()
    rig.d.close()  # stops Reachy once more, which a closed record leaves out
    (written,) = lines(journal)
    assert [x["event"] for x in written] == [
        "session_began", "said", "said", "moved", "stopped", "session_ended"]
    assert (written[1]["text"], written[1]["source"], written[1]["sentence"]) == ("שלום", "typed", None)
    assert (written[2]["text"], written[2]["source"], written[2]["sentence"]) == (
        "מה שלומך?", "saved", saved.id)
    assert written[2]["gestures"] == ["emotion:a"] and written[2]["recording"].endswith(".wav")
    assert all(x["time"].endswith("+00:00") and x["seconds"] >= 0 for x in written)


def test_a_new_session_gets_its_own_file_named_after_its_code(tmp_path):
    journal = Journal(tmp_path)
    journal.note("said", text="אחת")
    journal.begin("P 07/א")
    journal.note("said", text="שתיים")
    assert journal.session()["code"] == "P 07/א"
    assert journal.session()["file"].endswith("_P-07-א.jsonl")
    journal.close()
    first, second = lines(journal)
    assert first[-1] == first[-1] | {"event": "session_ended", "reason": "a new session began"}
    assert [x["event"] for x in second] == ["session_began", "said", "session_ended"]
    assert second[0]["code"] == "P 07/א" and second[1]["text"] == "שתיים"


def test_a_disk_problem_is_reported_and_does_not_stop_reachy(tmp_path):
    (tmp_path / "sessions").write_text("in the way")
    journal = Journal(tmp_path)
    journal.note("said", text="שלום")
    assert "can't be saved" in journal.session()["problem"]
