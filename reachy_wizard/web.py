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
from pydantic import BaseModel

from .director import Director
from .gestures import Catalog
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
               performer: Any, services: Callable[[], dict[str, Voice]]) -> None:
    hub = Hub()
    performer.on_change(hub.changed)
    director.on_change(hub.changed)
    gesture_names = catalog.names()
    known_gestures = {g["id"] for g in gesture_names}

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
            "problem": performer.error or director.notice,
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
