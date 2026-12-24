import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from reachy_wizard import web
from reachy_wizard.gestures import Catalog
from reachy_wizard.main import ReachyWizard
from reachy_wizard.services import Services
from tests.test_director import OFFLINE, Rig
from tests.test_gestures import FakeLibrary


class WebRig(Rig):
    def __init__(self, home, services=None):
        super().__init__(home)
        self.performer.error, self.performer.failures = None, 0
        self.performer.now = lambda: None
        self.performer.on_change = lambda cb: None
        self.picker.answer = ["emotion:cheerful1"]
        self.catalog = Catalog(FakeLibrary({"cheerful1": "Happy."}), FakeLibrary({"nod": "Nod."}))
        self.app = FastAPI()
        web.add_routes(self.app, self.d, self.store, self.catalog, self.performer,
                       services or (lambda: self.services))

    def client(self):
        return TestClient(self.app)


@pytest.fixture
def rig(tmp_path):
    r = WebRig(tmp_path)
    yield r
    r.d.close()


def test_a_new_device_can_use_the_app_straight_away(rig):
    c = rig.client()
    assert c.get("/api/state").status_code == 200
    assert c.post("/api/say", json={"text": "שלום"}).status_code == 200
    with c.websocket_connect("/ws") as ws:
        assert ws.receive_json()["sections"]


def test_other_websites_can_not_control_reachy(rig):
    """The SDK's own guard does this. There is no sign-in, so the app relies on it."""
    app = ReachyWizard().settings_app
    web.add_routes(app, rig.d, rig.store, rig.catalog, rig.performer, lambda: rig.services)
    c = TestClient(app, base_url="http://192.168.0.10:8042")
    say = {"json": {"text": "שלום"}}
    assert c.post("/api/say", headers={"Origin": "http://192.168.0.10:8042"}, **say).status_code == 200
    assert c.post("/api/say", headers={"Origin": "https://evil.example"}, **say).status_code == 403
    assert c.post("/api/say", headers={"Host": "evil.example"}, **say).status_code == 400
    assert len(rig.performer.played) == 1
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_json()


def test_state_has_the_sentences(rig):
    c = rig.client()
    c.post("/api/sentences", json={"section_id": rig.section, "text": "שלום"})
    state = c.get("/api/state").json()
    assert state["sections"][0]["sentences"][0]["text"] == "שלום"
    assert state["services"] == [{"id": "gemini", "label": "Gemini"}]


def test_say_play_stop_and_preview(rig):
    c = rig.client()
    assert c.post("/api/prepare", json={"text": "שלום"}).status_code == 200
    assert c.post("/api/say", json={"text": "שלום"}).status_code == 200
    s = c.post("/api/sentences", json={"section_id": rig.section, "text": "עוד"}).json()
    assert c.post(f"/api/play/{s['id']}").status_code == 200
    assert c.post("/api/preview", json={"gestures": ["dance:nod"]}).status_code == 200
    assert c.post("/api/stop").status_code == 200
    assert [p[0] for p in rig.performer.played] == ["שלום", "עוד", "Movement preview"]
    assert rig.performer.stops == 1


def test_editing_a_sentence(rig):
    c = rig.client()
    s = c.post("/api/sentences", json={"section_id": rig.section, "text": "שלום"}).json()
    url = f"/api/sentences/{s['id']}"
    assert c.patch(url, json={"gestures": ["dance:nod"]}).json()["gesture_locked"] is True
    assert c.patch(url, json={"gestures": None}).json()["gesture_locked"] is False
    voiced = c.patch(url, json={"voice": {"provider": "gemini", "voice": "Puck"}}).json()
    assert voiced["voice"]["voice"] == "Puck"
    assert c.patch(url, json={"text": "ביי"}).json()["voice"]["voice"] == "Puck"
    assert c.patch(url, json={"voice": None}).json()["voice"] is None
    target = rig.store.sections()[2].id
    assert c.patch(url, json={"section_id": target, "index": 0}).status_code == 200
    assert rig.store.sections()[2].sentences[0].id == s["id"]
    assert c.delete(url).status_code == 200
    assert c.delete(url).status_code == 400


def test_unknown_gestures_are_refused(rig):
    c = rig.client()
    assert c.post("/api/preview", json={"gestures": ["emotion:backflip"]}).status_code == 400


def test_sections_can_be_added_renamed_moved_and_deleted(rig):
    c = rig.client()
    s = c.post("/api/sections", json={"name": "Jokes"}).json()
    c.patch(f"/api/sections/{s['id']}", json={"name": "בדיחות", "index": 0})
    assert rig.store.sections()[0].name == "בדיחות"
    c.delete(f"/api/sections/{s['id']}")
    assert len(rig.store.sections()) == 3


def test_problems_arrive_as_plain_messages(rig):
    c = rig.client()
    rig.voice.error = OFFLINE
    r = c.post("/api/say", json={"text": "שלום"})
    assert (r.status_code, r.json()) == (
        502, {"message": "Can't reach Gemini.", "code": "OFFLINE"})
    r = c.post("/api/say", json={"text": " "})
    assert r.status_code == 400 and r.json()["message"] == "Type a sentence first."
    r = c.post("/api/say", json={"nonsense": 1})
    assert r.status_code == 400 and r.json()["message"]


def test_voices_test_and_default(rig):
    c = rig.client()
    assert c.get("/api/voices/gemini").json()[0]["id"] == "Kore"
    assert c.get("/api/voices/nope").status_code == 502
    puck = {"provider": "gemini", "voice": "Puck"}
    assert c.post("/api/voices/test", json={"voice": puck}).status_code == 200
    assert rig.voice.said[-1][1] == "Puck"
    assert c.put("/api/settings", json={"voice": puck}).status_code == 200
    assert c.get("/api/state").json()["settings"]["voice"] == puck


def test_gestures_are_listed(rig):
    assert {"id": "dance:nod", "label": "Nod", "kind": "dance"} in \
        rig.client().get("/api/gestures").json()


def test_one_persons_change_reaches_another_screen(rig):
    a, b = rig.client(), rig.client()
    with b.websocket_connect("/ws") as ws:
        assert ws.receive_json()["sections"][0]["sentences"] == []
        a.post("/api/sentences", json={"section_id": rig.section, "text": "שלום"})
        assert ws.receive_json()["sections"][0]["sentences"][0]["text"] == "שלום"


def test_keys_added_while_running_are_picked_up(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    s = Services(tmp_path)
    assert s() == {} and s.key("gemini") is None
    (tmp_path / "keys.json").write_text('{"GEMINI_API_KEY": "abc"}')
    assert list(s()) == ["gemini"] and s.key("gemini") == "abc"
    assert s()["gemini"] is s()["gemini"]


def test_an_unreadable_keys_file_is_shown_and_sentences_still_load(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    (tmp_path / "keys.json").write_text("{oops")
    r = WebRig(tmp_path, Services(tmp_path))
    state = r.client().get("/api/state").json()
    assert state["services"] == [] and len(state["sections"]) == 3
    assert "keys.json" in state["keys_problem"]
    assert Services(tmp_path).key("gemini") is None
    r.d.close()


def test_the_same_problem_again_is_new_to_the_screen(rig):
    c = rig.client()
    rig.performer.error, rig.performer.failures = "No speaker.", 1
    first = c.get("/api/state").json()
    rig.performer.failures = 2
    second = c.get("/api/state").json()
    assert first["problem"] == second["problem"] == "No speaker."
    assert first["problem_number"] != second["problem_number"]


def test_a_screen_that_can_not_be_updated_is_disconnected(rig, monkeypatch):
    c = rig.client()
    with c.websocket_connect("/ws") as ws:
        ws.receive_json()
        monkeypatch.setattr(rig.store, "sections", lambda: 1 / 0)
        rig.d._listeners[0]()
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
