import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from reachy_wizard import web
from reachy_wizard.gestures import Catalog
from reachy_wizard.performer import HIDING
from reachy_wizard.shows import Shows, Stage
from reachy_wizard.store import StoreError
from tests.test_director import OFFLINE, Rig, until
from tests.test_gestures import FakeLibrary


class Songs(FakeLibrary):
    pass


class ShowRig(Rig):
    def __init__(self, home):
        super().__init__(home)
        self.busy = False
        self.performer.busy = lambda: self.busy
        self.leans = []
        self.performer.lean = lambda pose=None, seconds=0.9: self.leans.append(pose)
        self.performer.error, self.performer.failures = None, 0
        self.performer.now = lambda: None
        self.performer.on_change = lambda cb: None
        self.catalog = Catalog(FakeLibrary({"cheerful1": "Happy."}), FakeLibrary({"nod": "Nod."}),
                               Songs({"las-ketchup": "A song."}))
        self.notes = []
        self.shows = Shows(home, self.catalog)
        self.stage = Stage(self.d, self.performer, self.catalog,
                           lambda event, **f: self.notes.append((event, f)), gap=0.01)
        self.app = FastAPI()
        web.add_routes(self.app, self.d, self.store, self.catalog, self.performer,
                       lambda: self.services, shows=self.shows, stage=self.stage)

    def texts(self):
        return [p[0] for p in self.performer.played]


@pytest.fixture
def rig(tmp_path):
    r = ShowRig(tmp_path)
    yield r
    r.stage.close()
    r.d.close()


HELLO = {"name": " שלום  ולהתראות ", "steps": [
    {"say": "היי!", "gestures": ["emotion:cheerful1"]},
    {"pause": 0.02},
    {"dance": "song:las-ketchup"},
    {"say": "ביי ביי!"},
]}


def test_shows_are_kept_and_checked(rig, tmp_path):
    show, = rig.shows.replace([HELLO])
    assert show.name == "שלום ולהתראות" and len(show.steps) == 4
    assert show.steps[0] == {"say": "היי!", "gestures": ["emotion:cheerful1"]}
    assert show.steps[3] == {"say": "ביי ביי!"}
    assert Shows(tmp_path, rig.catalog).get(show.id) == show
    for bad in ({"name": "", "steps": [{"say": "היי"}]},
                {"name": "x", "steps": []},
                {"name": "x", "steps": [{"say": "  "}]},
                {"name": "x", "steps": [{"say": "היי", "gestures": ["emotion:made_up"]}]},
                {"name": "x", "steps": [{"say": "היי", "gestures": ["song:las-ketchup"]}]},
                {"name": "x", "steps": [{"dance": "emotion:cheerful1"}]},
                {"name": "x", "steps": [{"pause": 0}]},
                {"name": "x", "steps": [{"pause": "long"}]},
                {"name": "x", "steps": [{"jump": 1}]},
                {"name": "x", "steps": ["היי"]},
                {"name": "x", "steps": [{"pause": 1}] * 41}):
        with pytest.raises(StoreError):
            rig.shows.replace([bad])
    # A show that was refused leaves the old ones as they were.
    assert rig.shows.all() == [show]


def test_a_damaged_shows_file_is_set_aside(rig, tmp_path):
    (tmp_path / "shows.json").write_text("{", encoding="utf-8")
    assert Shows(tmp_path, rig.catalog).all() == []
    assert list(tmp_path.glob("shows.damaged-*.json"))


def test_one_press_plays_every_step_in_order(rig):
    show, = rig.shows.replace([HELLO])
    rig.stage.start(show)
    until(lambda: rig.stage.status() is None)
    assert rig.texts() == ["היי!", "Las ketchup", "ביי ביי!"]
    assert rig.performer.played[0][2] == ["emotion:cheerful1"]
    assert rig.performer.played[1][2:] == (["song:las-ketchup"], "song:las-ketchup")
    # The last sentence had its movement chosen for it.
    assert rig.performer.played[2][2] == ["emotion:a"]
    assert [e for e, _ in rig.notes] == ["show_began", "show_ended"]
    assert rig.notes[-1][1] == {"show": show.name, "steps_done": 4, "of": 4}


def test_each_step_waits_for_the_one_before(rig):
    show, = rig.shows.replace([HELLO])
    perform = rig.performer.perform

    def performing(*a, **kw):
        perform(*a, **kw)
        rig.busy = True

    rig.performer.perform = performing
    rig.stage.start(show)
    until(lambda: rig.texts() == ["היי!"])
    time.sleep(0.1)
    assert rig.texts() == ["היי!"] and rig.stage.status()["step"] == 1
    assert rig.stage.status() == {"id": show.id, "name": show.name, "step": 1, "of": 4}
    rig.busy = False
    until(lambda: rig.texts() == ["היי!", "Las ketchup"])
    assert rig.stage.status()["step"] == 3


def test_stop_ends_the_show(rig):
    show, = rig.shows.replace([HELLO])
    rig.busy = True
    rig.stage.start(show)
    until(lambda: rig.texts() == ["היי!"])
    rig.stage.stop()
    rig.busy = False
    time.sleep(0.1)
    assert rig.texts() == ["היי!"] and rig.stage.status() is None
    until(lambda: rig.notes[-1][0] == "show_ended")
    assert rig.notes[-1][1]["steps_done"] == 0


def test_the_show_gives_way_when_reachy_is_made_to_say_something_else(rig):
    show, = rig.shows.replace([HELLO])
    rig.busy = True
    rig.stage.start(show)
    until(lambda: rig.texts() == ["היי!"])
    rig.d.say("רגע!", gestures=[])
    assert rig.stage.status() is None
    rig.busy = False
    time.sleep(0.1)
    assert rig.texts() == ["היי!", "רגע!"]


def test_stopping_only_a_dance_moves_on_to_the_next_step(rig):
    show, = rig.shows.replace([{"name": "x", "steps": [{"dance": "song:las-ketchup"}, {"say": "יופי!"}]}])
    rig.busy = True
    rig.stage.start(show)
    until(lambda: rig.texts() == ["Las ketchup"])
    rig.d.stop()
    rig.busy = False
    until(lambda: rig.texts() == ["Las ketchup", "יופי!"])


def test_a_voice_problem_stops_the_show_and_says_so(rig):
    show, = rig.shows.replace([HELLO])
    rig.voice.error = OFFLINE
    rig.stage.start(show)
    until(lambda: rig.stage.status() is None)
    until(lambda: rig.stage.problem)
    assert rig.stage.problem == "Can't reach Gemini. The show stopped."
    assert rig.texts() == []


def test_the_page_lists_the_shows_and_starts_one(rig):
    c = TestClient(rig.app)
    assert c.get("/api/state").json()["shows"] == []
    made = c.put("/api/shows", json={"shows": [HELLO]}).json()
    assert made[0]["steps"] == rig.shows.all()[0].steps
    state = c.get("/api/state").json()
    assert state["shows"] == [{"id": made[0]["id"], "name": "שלום ולהתראות", "steps": 4}]
    assert state["show"] is None
    assert c.get("/api/shows").json() == made
    rig.busy = True
    assert c.post(f"/api/shows/{made[0]['id']}/start").status_code == 200
    until(lambda: rig.texts() == ["היי!"])
    assert c.get("/api/state").json()["show"]["step"] == 1
    assert c.post("/api/stop").status_code == 200
    assert c.get("/api/state").json()["show"] is None
    assert c.post("/api/shows/nope/start").status_code == 400
    bad = c.put("/api/shows", json={"shows": [{"name": "x", "steps": [{"jump": 1}]}]})
    assert bad.status_code == 400 and json.loads(bad.content)["code"] == "INPUT"


PEEKABOO = {"name": "קוקו", "steps": [
    {"say": "היי!", "gestures": ["emotion:cheerful1"]},
    {"say": "איפה ריצ'י?", "gestures": ["emotion:cheerful1"], "hide": True},
    {"pause": 0.02},
    {"say": "קוקו!", "gestures": ["emotion:cheerful1"]},
]}


def test_reachy_hides_for_a_sentence_and_stays_hidden_until_the_next(rig):
    show, = rig.shows.replace([PEEKABOO])
    assert show.steps[1] == {"say": "איפה ריצ'י?", "hide": True}
    seen = []
    perform = rig.performer.perform

    def performing(text, *a, **kw):
        seen.append((text, len(rig.leans)))
        perform(text, *a, **kw)

    rig.performer.perform = performing
    rig.stage.start(show)
    until(lambda: rig.stage.status() is None)
    assert rig.texts() == ["היי!", "איפה ריצ'י?", "קוקו!"]
    # Down before the hiding sentence, which has no movement of its own, and up for the next.
    assert rig.leans == [HIDING, None]
    assert seen == [("היי!", 0), ("איפה ריצ'י?", 1), ("קוקו!", 2)]
    assert rig.performer.played[1][2] == [] and rig.performer.played[2][2] == ["emotion:cheerful1"]


def test_a_show_stopped_in_hiding_brings_reachy_back_up(rig):
    show, = rig.shows.replace([PEEKABOO])
    perform = rig.performer.perform

    def performing(text, *a, **kw):
        perform(text, *a, **kw)
        rig.busy = text == "איפה ריצ'י?"

    rig.performer.perform = performing
    rig.stage.start(show)
    until(lambda: rig.texts()[-1:] == ["איפה ריצ'י?"])
    rig.stage.stop()
    rig.busy = False
    until(lambda: rig.leans == [HIDING, None])
    assert rig.texts() == ["היי!", "איפה ריצ'י?"]
