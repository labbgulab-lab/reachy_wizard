"""Reachy Wizard: type a sentence and Reachy Mini says it, with matching movement."""

import logging
import os
import threading
from pathlib import Path

from reachy_mini import ReachyMini, ReachyMiniApp

from .compass import Compass
from .director import Director
from .gestures import Catalog, GesturePicker
from .journal import Journal
from .loudness import Speaker
from .performer import REST, Performer, RobotSound
from .personalities import Personalities
from .services import Services
from .store import Store
from .shows import Shows, Stage
from .talk import Conversation, Ears
from .web import add_routes

log = logging.getLogger("reachy_wizard")


class ReachyWizard(ReachyMiniApp):
    # 0.0.0.0 so phones on the same Wi-Fi can open it.
    custom_app_url: str | None = "http://0.0.0.0:8042"
    request_media_backend: str | None = None

    def run(self, reachy_mini: ReachyMini, stop_event: threading.Event) -> None:
        home = Path(os.environ.get("REACHY_WIZARD_HOME") or Path.home() / ".reachy_wizard")
        store = Store(home)
        services = Services(home)
        try:
            catalog = Catalog.load()
        except Exception:
            log.exception("Reachy's movements could not be loaded. Speech still works.")
            catalog = Catalog.empty()

        # Pins the targets to where the head is now, so nothing jumps.
        reachy_mini.enable_motors()
        reachy_mini.goto_target(REST[0], antennas=REST[1], body_yaw=REST[2], duration=1.0)

        speaker = Speaker()
        speaker.restore(store.settings().get("volume"))
        sound = RobotSound(reachy_mini)
        performer = Performer(reachy_mini, sound, catalog)
        director = Director(store, services, GesturePicker(lambda: services.key("gemini"), catalog),
                            performer)
        journal = Journal(home)
        director.watch(journal.note)
        personalities = Personalities(home)
        compass = Compass()
        conversation = Conversation(
            director, performer, personalities, lambda: services.key("openai"), catalog,
            lambda heard, deaf, speaking: Ears(reachy_mini, heard, deaf, speaking), journal.note,
            # Older Reachy software has no camera pictures to give.
            eyes=getattr(reachy_mini.media, "get_frame_jpeg", None),
            seeing=bool(store.settings().get("camera")),
            # Older Reachy software does not say where a voice comes from.
            compass=compass if compass.works() else None,
            following=bool(store.settings().get("follow")))
        shows, stage = Shows(home, catalog), Stage(director, performer, catalog, journal.note)
        add_routes(self.settings_app, director, store, catalog, performer, services,
                   journal, personalities, conversation, speaker, shows, stage)
        log.info("Ready. Sentences, keys and session records are in %s", home)
        try:
            # With no time limit, Windows would not let Ctrl+C through.
            while not stop_event.wait(0.5):
                pass
        finally:
            stage.close()
            conversation.close()
            director.close()
            journal.close()
            performer.close()
            sound.close()
            speaker.close()
            compass.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # httpx logs every web address it calls, which is noise here.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = ReachyWizard()
    try:
        app.wrapped_run()
    except KeyboardInterrupt:
        app.stop()
