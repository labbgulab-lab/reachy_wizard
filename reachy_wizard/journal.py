"""A written record of each session: what Reachy said, heard and did, and when.

Each session is one file in the `sessions` folder, with one JSON object on each line.
"""

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("reachy_wizard.journal")

MAX_CODE = 40
NOT_SAVED = "The session record can't be saved. Check the disk on the machine running this app."


class Journal:
    def __init__(self, home: Path):
        self.folder = Path(home) / "sessions"
        self._lock = threading.Lock()
        self._file: Any = None
        self._name: str | None = None
        self._code = ""
        self._began: datetime | None = None
        self._clock = 0.0
        self._closed = False
        self.problem: str | None = None

    def begin(self, code: str = "") -> None:
        """End the session being recorded and start a new one under this code."""
        with self._lock:
            self._end("a new session began")
            self._code = " ".join(code.split())[:MAX_CODE]
            self._open()

    def note(self, event: str, **fields: Any) -> None:
        """Add one line. Never raises: a full disk must not stop Reachy."""
        with self._lock:
            if self._closed:
                return
            if self._file is None:
                self._open()
            self._write(event, fields)

    def session(self) -> dict[str, Any]:
        with self._lock:
            return {"code": self._code, "file": self._name,
                    "began": self._began.isoformat(timespec="seconds") if self._began else None,
                    "problem": self.problem}

    def close(self) -> None:
        with self._lock:
            self._end("the app stopped")
            self._closed = True

    # Inside

    def _open(self) -> None:
        self._began, self._clock = datetime.now().astimezone(), time.monotonic()
        label = re.sub(r"[^\w-]+", "-", self._code).strip("-")
        name = self._began.strftime("%Y-%m-%d_%H%M%S") + (f"_{label}" if label else "") + ".jsonl"
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            self._file = open(self.folder / name, "a", encoding="utf-8")
            # What people said is in here, so only this account may read it.
            os.chmod(self.folder / name, 0o600)
        except OSError:
            log.exception("Could not start the session record")
            self._file, self._name, self.problem = None, None, NOT_SAVED
            return
        self._name, self.problem = name, None
        self._write("session_began", {"code": self._code})

    def _write(self, event: str, fields: dict[str, Any]) -> None:
        if self._file is None:
            return
        line = {"time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                "seconds": round(time.monotonic() - self._clock, 2), "event": event, **fields}
        try:
            self._file.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
            self._file.flush()
        except (OSError, ValueError):
            log.exception("Could not write to the session record")
            self.problem = NOT_SAVED

    def _end(self, reason: str) -> None:
        if self._file is None:
            return
        self._write("session_ended", {"reason": reason})
        try:
            self._file.close()
        except OSError:
            pass
        self._file = self._name = self._began = None
