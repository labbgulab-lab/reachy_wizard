"""The voice services Reachy can speak with."""

import base64
import json
import logging
import os
import struct
import wave
from io import BytesIO
from pathlib import Path
from typing import Any, Protocol

import httpx
import numpy as np

log = logging.getLogger("reachy_wizard.voices")

RATE = 24000
# OpenAI is not a voice: it listens and answers in a conversation.
KEY_NAMES = {"gemini": "GEMINI_API_KEY", "elevenlabs": "ELEVENLABS_API_KEY",
             "openai": "OPENAI_API_KEY"}


class VoiceError(Exception):
    """A sentence could not be recorded. The message is for the person using the app."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code


def load_keys(home: Path) -> dict[str, str]:
    """The keys by service. Raises VoiceError if there are none because of a faulty file."""
    saved: Any = {}
    problem = None
    path = Path(home) / "keys.json"
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            saved = None
        if not isinstance(saved, dict):
            saved = {}
            problem = ("The app can't read keys.json. Check its quotes, and that there is no comma "
                       "after the last key.")
    elif path.with_name("keys.json.txt").exists():
        problem = "The keys file is named keys.json.txt. Rename it to keys.json."
    keys = {}
    for provider, name in KEY_NAMES.items():
        value = (os.environ.get(name) or str(saved.get(name) or "")).strip()
        if value:
            keys[provider] = value
    if problem and not keys:
        raise VoiceError(problem, "BAD_FILE")
    return keys


class Voice(Protocol):
    id: str
    label: str

    def voices(self) -> list[dict[str, str]]: ...

    def speak(self, text: str, voice: str) -> bytes: ...


class _Service:
    id = ""
    label = ""
    key_header = ""

    def __init__(self, key: str, http: httpx.Client | None = None):
        self._key = key
        self._http = http or httpx.Client(timeout=httpx.Timeout(60, connect=6))

    def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        # Raised "from None" so a traceback can never carry the request's key.
        try:
            reply = self._http.request(method, url, headers={self.key_header: self._key}, **kwargs)
        except httpx.TransportError:
            raise VoiceError(
                f"Can't reach {self.label}. Saved sentences still work.", "OFFLINE") from None
        except UnicodeEncodeError:
            raise self._bad_key() from None
        if reply.is_success:
            return reply
        log.warning("%s answered with status %s", self.label, reply.status_code)
        if reply.status_code in (401, 403) or "API_KEY_INVALID" in reply.text:
            raise self._bad_key()
        if reply.status_code == 429:
            raise VoiceError(f"{self.label}'s usage limit is reached. Try again later.", "QUOTA")
        raise self._failed()

    def _bad_key(self) -> VoiceError:
        return VoiceError(f"{self.label} didn't accept the key in keys.json.", "BAD_KEY")

    def _failed(self) -> VoiceError:
        return VoiceError(f"{self.label} couldn't record that sentence. Try again.", "FAILED")

    def _wav(self, data: bytes) -> bytes:
        try:
            return normalise(data)
        except (ValueError, EOFError, wave.Error, struct.error):
            raise self._failed() from None


class GeminiVoice(_Service):
    id = "gemini"
    label = "Gemini"
    key_header = "x-goog-api-key"
    model = "gemini-3.8-flash-tts"
    url = "https://generativelanguage.googleapis.com/v1beta/interactions"
    names = ("Kore Aoede Puck Charon Zephyr Fenrir Leda Orus Callirrhoe Autonoe Enceladus "
             "Iapetus Umbriel Algieba Despina Erinome Algenib Rasalgethi Laomedeia Achernar "
             "Alnilam Schedar Gacrux Pulcherrima Achird Zubenelgenubi Vindemiatrix Sadachbia "
             "Sadaltager Sulafat").split()

    def voices(self) -> list[dict[str, str]]:
        return [{"id": n, "name": n} for n in self.names]

    def speak(self, text: str, voice: str) -> bytes:
        reply = self._request("POST", self.url, json={
            "model": self.model,
            "input": [{"type": "user_input", "content": [{"type": "text", "text": text}]}],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [{"voice": voice}]},
        })
        try:
            clips = [part["data"]
                     for step in reply.json()["steps"] if step.get("type") == "model_output"
                     for part in step.get("content", []) if part.get("type") == "audio"]
            audio = base64.b64decode(clips[-1])
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise self._failed() from None
        return self._wav(audio)


class ElevenLabsVoice(_Service):
    id = "elevenlabs"
    label = "ElevenLabs"
    key_header = "xi-api-key"
    model = "eleven_v4"
    base = "https://api.elevenlabs.io"

    def voices(self) -> list[dict[str, str]]:
        found: list[dict[str, str]] = []
        params: dict[str, Any] = {"page_size": 100}
        for _ in range(20):
            reply = self._request("GET", f"{self.base}/v2/voices", params=params)
            try:
                page = reply.json()
                found += [{"id": v["voice_id"], "name": v.get("name") or v["voice_id"]}
                          for v in page["voices"]]
            except (ValueError, KeyError, TypeError):
                raise self._failed() from None
            if not page.get("has_more") or not page.get("next_page_token"):
                break
            params["next_page_token"] = page["next_page_token"]
        return found

    def speak(self, text: str, voice: str) -> bytes:
        reply = self._request(
            "POST", f"{self.base}/v1/text-to-dialogue", params={"output_format": "wav_24000"},
            json={"model_id": self.model, "inputs": [{"text": text, "voice_id": voice}]})
        return self._wav(reply.content)


class ElevenLabsQuickVoice(ElevenLabsVoice):
    """The same voices through the model made for quick answers: less waiting for each sentence."""

    id = QUICK = "elevenlabs_quick"
    label = "ElevenLabs, quicker"
    model = "eleven_v4_turbo"

    def speak(self, text: str, voice: str) -> bytes:
        reply = self._request(
            "POST", f"{self.base}/v1/text-to-speech/{voice}/stream",
            params={"output_format": f"pcm_{RATE}"}, json={"model_id": self.model, "text": text})
        sound = reply.content[:len(reply.content) // 2 * 2]
        if not sound:
            raise self._failed()
        out = BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(sound)
        return out.getvalue()


def available(keys: dict[str, str]) -> dict[str, Voice]:
    # The quicker voices come with the same key as ElevenLabs' usual ones.
    makers = {"gemini": (GeminiVoice, "gemini"), "elevenlabs": (ElevenLabsVoice, "elevenlabs"),
              ElevenLabsQuickVoice.QUICK: (ElevenLabsQuickVoice, "elevenlabs")}
    return {p: make(keys[key]) for p, (make, key) in makers.items() if key in keys}


def normalise(data: bytes) -> bytes:
    """Return the clip as a 24 kHz mono 16-bit WAV with a correct header."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    channels = rate = bits = 0
    samples = b""
    at = 12
    while at + 8 <= len(data):
        name, size = data[at:at + 4], struct.unpack("<I", data[at + 4:at + 8])[0]
        body = data[at + 8:at + 8 + size]
        if name == b"fmt ":
            _, channels, rate, _, _, bits = struct.unpack("<HHIIHH", body[:16])
        elif name == b"data":
            # Services that stream write a placeholder length here, so slicing
            # past the end and taking what is really there is deliberate.
            samples = body
            break
        at += 8 + size + size % 2
    if bits != 16 or channels < 1 or rate < 1:
        raise ValueError("unsupported WAV format")
    samples = samples[:len(samples) // (2 * channels) * (2 * channels)]
    if not samples:
        raise ValueError("no audio")
    audio = np.frombuffer(samples, dtype="<i2").reshape(-1, channels).mean(axis=1)
    if rate != RATE:
        count = max(1, round(len(audio) * RATE / rate))
        audio = np.interp(np.arange(count) * rate / RATE, np.arange(len(audio)), audio)
    out = BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(np.round(audio).astype("<i2").tobytes())
    return out.getvalue()
