"""Program layout: which cameras are on screen and how the screen is split.

The operator sets it on the console; the console stage and every audience
screen (/live) show the same layout. Kept in data/layout.json so it survives
a restart.

  single  one camera, full screen                 1 slot
  split   two cameras side by side                2 slots
  main3   one big camera + two small on the right 3 slots
  grid    2 x 2                                    4 slots
  main4   one big camera + three small below      4 slots
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

MODES = {"single": 1, "split": 2, "main3": 3, "grid": 4, "main4": 4}


class Layout:
    def __init__(self, path: Path, camera_ids):
        self.path = Path(path)
        self._camera_ids = camera_ids       # callable -> list of enabled camera ids
        self._lock = threading.Lock()
        self.mode = "single"
        self.slots: list[str | None] = []
        self.rev = 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self._apply(data.get("mode"), data.get("slots"))
        except (OSError, ValueError):
            self._apply(None, None)

    def _apply(self, mode, slots) -> None:
        cams = self._camera_ids()
        if mode not in MODES:
            mode = {0: "single", 1: "single", 2: "split", 3: "main3"}.get(len(cams), "grid")
        n = MODES[mode]
        slots = [s if s in cams else None for s in (slots or [])][:n]
        free = [c for c in cams if c not in slots]
        while len(slots) < n:
            slots.append(free.pop(0) if free else None)
        for i in range(n):          # fill gaps left by removed cameras
            if slots[i] is None and free:
                slots[i] = free.pop(0)
        self.mode, self.slots = mode, slots

    def set(self, mode: str | None = None, slots: list | None = None) -> dict:
        with self._lock:
            if mode is not None and mode not in MODES:
                raise ValueError(f"unknown layout {mode!r}")
            self._apply(mode or self.mode, slots if slots is not None else self.slots)
            self.rev += 1
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps({"mode": self.mode, "slots": self.slots}), encoding="utf-8")
            except OSError:
                pass
            return self.snapshot()

    def refresh(self) -> None:
        """Cameras changed in Settings: drop cameras that are gone."""
        with self._lock:
            self._apply(self.mode, self.slots)
            self.rev += 1

    def snapshot(self) -> dict:
        return {"mode": self.mode, "slots": list(self.slots), "rev": self.rev, "modes": MODES}
