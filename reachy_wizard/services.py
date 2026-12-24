"""The voice services that have a key right now."""

import threading
from pathlib import Path

from .voices import Voice, VoiceError, available, load_keys


class Services:
    """Notices keys added to keys.json without restarting the app."""

    def __init__(self, home: Path):
        self._home = home
        self._lock = threading.Lock()
        self._keys: dict[str, str] = {}
        self._services: dict[str, Voice] = {}

    def __call__(self) -> dict[str, Voice]:
        with self._lock:
            keys = load_keys(self._home)
            if keys != self._keys:
                self._keys, self._services = keys, available(keys)
            return dict(self._services)

    def key(self, provider: str) -> str | None:
        try:
            return load_keys(self._home).get(provider)
        except VoiceError:
            return None
