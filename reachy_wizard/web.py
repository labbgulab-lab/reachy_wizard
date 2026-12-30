"""The web API behind the phone and computer screens.

There is no sign-in: anyone on the same Wi-Fi can use it. The SDK's web server refuses
requests that come from other websites.
"""

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field

from .director import Director
from .gestures import Catalog, POSES
from .loudness import LoudnessError
from .store import Store, StoreError, VoiceChoice
from .voices import Voice, VoiceError

log = logging.getLogger("reachy_wizard.web")

QUIET = {"/api/prepare"}
VOICE_TEST = "שלום! זה הקול שלי."


class VoiceIn(BaseModel):
    provider: str
    voice: str

    def choice(self) -> VoiceChoice:
        return VoiceChoice(self.provider, self.voice)


class SpeechIn(BaseModel):
    text: str
    voice: VoiceIn | None = None


class SentenceIn(SpeechIn):
    section_id: str


class SentenceChange(BaseModel):
    text: str = ""
    voice: VoiceIn | None = None
    gestures: list[str] | None = None
    section_id: str = ""
    index: int = 0


class SectionIn(BaseModel):
    name: str


class SectionChange(BaseModel):
    name: str = ""
    index: int = 0


class GesturesIn(BaseModel):
    gestures: list[str]


class VoiceSetting(BaseModel):
    voice: VoiceIn


class SessionIn(BaseModel):
    code: str = ""


class PersonalityIn(BaseModel):
    name: str
    instructions: str
    opening: str = ""
    movement: str = ""


class PersonalityChange(BaseModel):
    name: str = ""
    instructions: str = ""
    opening: str = ""
    movement: str = ""


class TalkIn(BaseModel):
    personality_id: str


class HeardIn(BaseModel):
    # What the other person said. Left out when they said nothing.
    text: str | None = None


class MicrophoneIn(BaseModel):
    on: bool


class DanceIn(BaseModel):
    id: str


class ShowIn(BaseModel):
    name: str
    steps: list[dict[str, Any]]


class ShowsIn(BaseModel):
    shows: list[ShowIn] = Field(max_length=20)


class VolumeIn(BaseModel):
    volume: int = Field(ge=0, le=100)


class Hub:
    """Wakes every open screen when something changes."""

    def __init__(self) -> None:
        self._screens: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = set()

    def join(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Event]:
        screen = (asyncio.get_running_loop(), asyncio.Event())
        self._screens.add(screen)
        return screen

    def leave(self, screen: tuple[asyncio.AbstractEventLoop, asyncio.Event]) -> None:
        self._screens.discard(screen)

    def changed(self) -> None:
        for loop, event in list(self._screens):
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                self._screens.discard((loop, event))


def _problem(status: int, message: str, code: str) -> JSONResponse:
    return JSONResponse({"message": message, "code": code}, status)


def add_routes(app: FastAPI, director: Director, store: Store, catalog: Catalog,
               performer: Any, services: Callable[[], dict[str, Voice]],
               journal: Any = None, personalities: Any = None, conversation: Any = None,
               speaker: Any = None, shows: Any = None, stage: Any = None) -> None:
    hub = Hub()
    performer.on_change(hub.changed)
    director.on_change(hub.changed)
    if stage:
        stage.on_change(hub.changed)
    if conversation:
        conversation.on_change(hub.changed)
    gesture_names = catalog.names() + POSES
    # A dance with music is a show of its own, and no movement for a sentence.
    known_gestures = {g["id"] for g in gesture_names if g["kind"] in ("emotion", "dance", "pose")}
    dances = {g["id"]: g["label"] for g in gesture_names if g["kind"] in ("dance", "song", "own")}

    class Route(APIRoute):
        # Done here rather than in middleware because these routes are added
        # after the app's web server has already started.
        def get_route_handler(self) -> Callable[[Request], Any]:
            inner = super().get_route_handler()
            path = self.path

            async def handler(request: Request) -> Response:
                try:
                    response = await inner(request)
                except StoreError as e:
                    return _problem(400, str(e), "INPUT")
                except VoiceError as e:
                    return _problem(502, str(e), e.code)
                except LoudnessError as e:
                    return _problem(502, str(e), "VOLUME")
                except RequestValidationError:
                    return _problem(400, "The app sent something unexpected. Reload the page.",
                                    "INPUT")
                if request.method != "GET" and path not in QUIET:
                    hub.changed()
                return response

            return handler

    api = APIRouter(route_class=Route)

    def state() -> dict[str, Any]:
        voice = director.default_voice()
        ready: dict[str, Voice] = {}
        keys_problem = None
        try:
            ready = services()
        except VoiceError as e:
            keys_problem = str(e)
        return {
            "sections": [asdict(s) for s in store.sections()],
            "settings": {"voice": asdict(voice) if voice else None},
            "services": [{"id": s.id, "label": s.label} for s in ready.values()],
            "keys_problem": keys_problem,
            "now": performer.now(),
            "problem": (performer.error or director.notice or (stage and stage.problem)
                        or (journal and journal.problem)),
            # Without the steps, which only matter to whoever writes a show.
            "shows": [{"id": s.id, "name": s.name, "steps": len(s.steps)}
                      for s in (shows.all() if shows else [])],
            "show": stage.status() if stage else None,
            "session": journal.session() if journal else None,
            # Without the instructions, which are long and only needed to edit one.
            "personalities": [{"id": p.id, "name": p.name}
                              for p in (personalities.all() if personalities else [])],
            "talk": ({**conversation.status(), "quick": director.quick,
                      "can_be_quick": director.can_be_quick()} if conversation else None),
            # None hides the volume control, for a robot whose software does not say.
            "volume": speaker.volume() if speaker else None,
            # Lets a screen tell the same problem happening again from an old one.
            "problem_number": performer.failures,
        }

    def check_gestures(ids: list[str]) -> list[str]:
        if len(ids) > 2 or not set(ids) <= known_gestures:
            raise StoreError("Reachy doesn't know that movement.")
        return ids

    def choice(voice: VoiceIn | None) -> VoiceChoice | None:
        return voice.choice() if voice else None

    @api.get("/api/state")
    def get_state() -> dict[str, Any]:
        return state()

    @api.get("/api/gestures")
    def get_gestures() -> list[dict[str, str]]:
        return gesture_names

    @api.post("/api/prepare")
    def prepare(body: SpeechIn) -> dict[str, bool]:
        director.prepare(body.text, choice(body.voice))
        return {"ok": True}

    @api.post("/api/say")
    def say(body: SpeechIn) -> dict[str, bool]:
        director.say(body.text, choice(body.voice))
        return {"ok": True}

    @api.post("/api/stop")
    def stop() -> dict[str, bool]:
        # Stop must leave Reachy silent, so a conversation waits to be resumed.
        if conversation:
            conversation.pause()
        if stage:
            stage.stop()
        director.stop()
        return {"ok": True}

    @api.post("/api/play/{sentence_id}")
    def play(sentence_id: str) -> dict[str, bool]:
        director.play(sentence_id)
        return {"ok": True}

    @api.post("/api/preview")
    def preview(body: GesturesIn) -> dict[str, bool]:
        director.preview(check_gestures(body.gestures))
        return {"ok": True}

    @api.post("/api/dance")
    def dance(body: DanceIn) -> dict[str, bool]:
        if body.id not in dances:
            raise StoreError("Reachy doesn't know that dance.")
        director.dance(body.id, dances[body.id], catalog.sound(body.id))
        return {"ok": True}

    @api.post("/api/dance/stop")
    def stop_dance() -> dict[str, bool]:
        # Only the dance: a conversation it was part of goes on.
        director.stop()
        return {"ok": True}

    if shows and stage:
        @api.get("/api/shows")
        def get_shows() -> list[dict[str, Any]]:
            return [asdict(s) for s in shows.all()]

        @api.put("/api/shows")
        def put_shows(body: ShowsIn) -> list[dict[str, Any]]:
            stage.stop()
            return [asdict(s) for s in shows.replace([s.model_dump() for s in body.shows])]

        @api.post("/api/shows/{show_id}/start")
        def start_show(show_id: str) -> dict[str, bool]:
            show = shows.get(show_id)
            # A show is Reachy's alone: a conversation waits to be resumed.
            if conversation:
                conversation.pause()
            stage.start(show)
            return {"ok": True}

    @api.post("/api/sections")
    def add_section(body: SectionIn) -> dict[str, Any]:
        return asdict(store.add_section(body.name))

    @api.patch("/api/sections/{section_id}")
    def change_section(section_id: str, body: SectionChange) -> dict[str, bool]:
        if "name" in body.model_fields_set:
            store.rename_section(section_id, body.name)
        if "index" in body.model_fields_set:
            store.move_section(section_id, body.index)
        return {"ok": True}

    @api.delete("/api/sections/{section_id}")
    def delete_section(section_id: str) -> dict[str, bool]:
        store.delete_section(section_id)
        return {"ok": True}

    @api.post("/api/sentences")
    def add_sentence(body: SentenceIn) -> dict[str, Any]:
        return asdict(director.save(body.section_id, body.text, choice(body.voice)))

    @api.patch("/api/sentences/{sentence_id}")
    def change_sentence(sentence_id: str, body: SentenceChange) -> dict[str, Any]:
        given = body.model_fields_set
        changes: dict[str, Any] = {}
        if "text" in given:
            changes["text"] = body.text
        if "voice" in given:
            changes["voice"] = choice(body.voice)
        if "gestures" in given:
            changes["gestures"] = (None if body.gestures is None
                                   else check_gestures(body.gestures))
        if changes:
            director.edit(sentence_id, **changes)
        if "section_id" in given:
            store.move_sentence(sentence_id, body.section_id, body.index)
        return asdict(store.sentence(sentence_id))

    @api.delete("/api/sentences/{sentence_id}")
    def delete_sentence(sentence_id: str) -> dict[str, bool]:
        store.delete_sentence(sentence_id)
        return {"ok": True}

    @api.get("/api/voices/{provider}")
    def get_voices(provider: str) -> list[dict[str, str]]:
        service = services().get(provider)
        if service is None:
            raise VoiceError("Add a key for that voice service to keys.json first.", "NO_KEY")
        return service.voices()

    @api.post("/api/voices/test")
    def test_voice(body: VoiceSetting) -> dict[str, bool]:
        director.say(VOICE_TEST, body.voice.choice())
        return {"ok": True}

    @api.put("/api/settings")
    def change_settings(body: VoiceSetting) -> dict[str, bool]:
        director.set_default_voice(body.voice.choice())
        return {"ok": True}

    if speaker:
        @api.put("/api/volume")
        def set_volume(body: VolumeIn) -> dict[str, int]:
            volume = speaker.set(body.volume)
            # Kept, because a robot can come back from a restart quieter than it was left.
            store.update_settings(volume=volume)
            return {"volume": volume}

    if journal:
        @api.post("/api/session")
        def new_session(body: SessionIn) -> dict[str, Any]:
            journal.begin(body.code)
            return journal.session()

    if personalities:
        @api.get("/api/personalities/{personality_id}")
        def get_personality(personality_id: str) -> dict[str, Any]:
            return asdict(personalities.get(personality_id))

        @api.post("/api/personalities")
        def add_personality(body: PersonalityIn) -> dict[str, Any]:
            check_gestures([body.movement] if body.movement else [])
            return asdict(personalities.add(body.name, body.instructions, body.opening,
                                            body.movement))

        @api.patch("/api/personalities/{personality_id}")
        def change_personality(personality_id: str, body: PersonalityChange) -> dict[str, Any]:
            check_gestures([body.movement] if body.movement else [])
            changes = {name: getattr(body, name) for name in body.model_fields_set}
            return asdict(personalities.update(personality_id, **changes))

        @api.delete("/api/personalities/{personality_id}")
        def delete_personality(personality_id: str) -> dict[str, bool]:
            personalities.delete(personality_id)
            return {"ok": True}

    if conversation:
        @api.post("/api/talk/start")
        def start_talking(body: TalkIn) -> dict[str, bool]:
            conversation.start(body.personality_id)
            return {"ok": True}

        @api.post("/api/talk/pause")
        def pause_talking() -> dict[str, bool]:
            conversation.pause()
            return {"ok": True}

        @api.post("/api/talk/resume")
        def resume_talking() -> dict[str, bool]:
            conversation.resume()
            return {"ok": True}

        @api.post("/api/talk/heard")
        def answer_for_them(body: HeardIn) -> dict[str, bool]:
            conversation.tell(body.text)
            return {"ok": True}

        @api.put("/api/talk/microphone")
        def use_microphone(body: MicrophoneIn) -> dict[str, bool]:
            conversation.use_microphone(body.on)
            return {"ok": True}

        @api.put("/api/talk/camera")
        def use_camera(body: MicrophoneIn) -> dict[str, bool]:
            conversation.use_camera(body.on)
            # Kept, so that whoever chose to switch the camera off does not have to do it again.
            store.update_settings(camera=conversation.status()["camera"])
            return {"ok": True}

        @api.put("/api/talk/follow")
        def use_following(body: MicrophoneIn) -> dict[str, bool]:
            conversation.use_following(body.on)
            store.update_settings(follow=conversation.status()["following"])
            return {"ok": True}

        @api.put("/api/talk/quick")
        def answer_sooner(body: MicrophoneIn) -> dict[str, bool]:
            director.use_quick_voice(body.on)
            return {"ok": True}

        @api.post("/api/talk/end")
        def end_talking() -> dict[str, bool]:
            conversation.end()
            return {"ok": True}

    @api.websocket("/ws")
    async def live(ws: WebSocket) -> None:
        await ws.accept()
        screen = hub.join()
        event = screen[1]

        async def send() -> None:
            try:
                while True:
                    event.clear()
                    await ws.send_json(await asyncio.to_thread(state))
                    await event.wait()
            except Exception:
                # Hanging up makes the screen reconnect instead of showing old news.
                log.exception("A screen could not be updated")
                await ws.close(1011)

        sender = asyncio.create_task(send())
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.leave(screen)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)

    app.include_router(api)
