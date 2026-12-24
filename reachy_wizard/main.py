"""Reachy Wizard: type a sentence and Reachy Mini says it, with matching movement."""

import logging
import os
import threading
from pathlib import Path

from reachy_mini import ReachyMini, ReachyMiniApp

from .director import Director
from .gestures import Catalog, GesturePicker
from .performer import REST, Performer, RobotSound
from .services import Services
from .store import Store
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

        sound = RobotSound(reachy_mini)
        performer = Performer(reachy_mini, sound, catalog)
        director = Director(store, services, GesturePicker(lambda: services.key("gemini"), catalog),
                            performer)
        add_routes(self.settings_app, director, store, catalog, performer, services)
        log.info("Ready. Sentences and keys are in %s", home)
        try:
            # With no time limit, Windows would not let Ctrl+C through.
            while not stop_event.wait(0.5):
                pass
        finally:
            director.close()
            performer.close()
            sound.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    # httpx logs every web address it calls, which is noise here.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    app = ReachyWizard()
    try:
        app.wrapped_run()
    except KeyboardInterrupt:
        app.stop()
