"""The web API behind the phone and computer screens."""

import asyncio
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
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

COOKIE = "reachy_wizard"
TRIES, LOCK_SECONDS = 5, 30
OPEN = {"/api/session", "/api/pin"}
QUIET = {"/api/session", "/api/pin", "/api/prepare"}
VOICE_TEST = "שלום! זה הקול שלי."
clock = time.monotonic


class VoiceIn(BaseModel):
    provider: str
    voice: str

    def choice(self) -> VoiceChoice:
        return VoiceChoice(self.provider, self.voice)


class PinIn(BaseModel):
    pin: str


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


class Gate:
    """The PIN, and who has given it."""

    def __init__(self, store: Store):
        self._store = store
        self._lock = threading.Lock()
        self._wrong: dict[str, tuple[int, float]] = {}
        if "secret" not in store.settings():
            store.update_settings(secret=secrets.token_hex(32))

    def pin_set(self) -> bool:
        return "pin" in self._store.settings()

    def token(self) -> str:
        """Changes whenever the PIN does, so an old cookie stops working."""
        s = self._store.settings()
        return hmac.new(s["secret"].encode(), s["pin"]["hash"].encode(), "sha256").hexdigest()

    def signed_in(self, cookies: dict[str, str]) -> bool:
        return self.pin_set() and hmac.compare_digest(
            cookies.get(COOKIE, "").encode(), self.token().encode())

    def enter(self, pin: str, who: str) -> tuple[int, str]:
        """Check the PIN, or choose it if there is none. Returns a status and message."""
        with self._lock:
            wrong, since = self._wrong.get(who, (0, 0.0))
            if wrong >= TRIES:
                if clock() - since < LOCK_SECONDS:
                    return 429, "Too many wrong tries. Wait 30 seconds."
                wrong = 0
            if not self.pin_set():
                if not re.fullmatch(r"[0-9]{4,8}", pin):
                    return 400, "Choose a PIN of 4 to 8 digits."
                salt = secrets.token_hex(16)
                self._store.update_settings(pin={"salt": salt, "hash": _scrypt(pin, salt)})
                return 200, ""
            saved = self._store.settings()["pin"]
            if hmac.compare_digest(_scrypt(pin, saved["salt"]), saved["hash"]):
                self._wrong.pop(who, None)
                return 200, ""
            self._wrong[who] = (wrong + 1, clock())
            return 401, "Wrong PIN."


def _scrypt(pin: str, salt: str) -> str:
    return hashlib.scrypt(pin.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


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
    gate, hub = Gate(store), Hub()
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
                if path not in OPEN and not gate.signed_in(request.cookies):
                    return _problem(401, "Enter the PIN.", "PIN")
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

    @api.get("/api/session")
    def session(request: Request) -> dict[str, bool]:
        return {"pin_set": gate.pin_set(), "signed_in": gate.signed_in(request.cookies)}

    @api.post("/api/pin")
    def enter_pin(body: PinIn, request: Request) -> JSONResponse:
        who = request.client.host if request.client else "?"
        status, message = gate.enter(body.pin, who)
        if status != 200:
            return _problem(status, message, "PIN")
        reply = JSONResponse({"ok": True})
        reply.set_cookie(COOKIE, gate.token(), max_age=60 * 60 * 24 * 180,
                         httponly=True, samesite="strict")
        return reply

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
        if not gate.signed_in(ws.cookies):
            await ws.close(1008)
            return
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
