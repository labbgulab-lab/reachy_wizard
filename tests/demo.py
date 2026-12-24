"""Run the screens with a stand-in voice and robot: python -m tests.demo [folder]

Nothing here needs a key, a robot or a speaker. Typing "offline" makes the voice fail.
"""

import io
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from reachy_wizard.director import Director
from reachy_wizard.gestures import Catalog
from reachy_wizard.performer import Performer
from reachy_wizard.store import Store
from reachy_wizard.voices import VoiceError
from reachy_wizard.web import add_routes


class ToneVoice:
    def __init__(self, provider, label, names):
        self.id, self.label, self._names = provider, label, names

    def voices(self):
        return [{"id": n, "name": n} for n in self._names]

    def speak(self, text, voice):
        time.sleep(0.8)
        if "offline" in text:
            raise VoiceError(f"Can't reach {self.label}. Saved sentences still work.", "OFFLINE")
        t = np.arange(int(24000 * max(1.0, len(text) * 0.07))) / 24000
        tone = 1500 * np.sin(2 * np.pi * 220 * t) * (np.sin(2 * np.pi * 3 * t) > -0.5)
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(tone.astype("<i2").tobytes())
        return out.getvalue()


class SimplePicker:
    def pick(self, text):
        if "?" in text:
            return ["emotion:curious1"]
        return ["emotion:grateful1"] if "תודה" in text else ["emotion:cheerful1"]


class StillRobot:
    def set_target(self, **pose):
        pass


class SilentSound:
    def play(self, path):
        pass

    def stop(self):
        pass

    def set_sway(self, on):
        pass


VOICES = {
    "gemini": ToneVoice("gemini", "Gemini", ["Kore", "Aoede", "Puck"]),
    "elevenlabs": ToneVoice("elevenlabs", "ElevenLabs", ["Noa", "Yossi"]),
}


def main():
    home = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
    store, catalog = Store(home), Catalog.load()
    performer = Performer(StillRobot(), SilentSound(), catalog)
    director = Director(store, lambda: VOICES, SimplePicker(), performer)
    app = FastAPI()
    static = Path(__file__).parent.parent / "reachy_wizard" / "static"
    app.mount("/static", StaticFiles(directory=static), name="static")
    app.get("/")(lambda: FileResponse(static / "index.html"))
    add_routes(app, director, store, catalog, performer, lambda: VOICES)
    uvicorn.run(app, host="127.0.0.1", port=8043, log_level="warning")


if __name__ == "__main__":
    main()
