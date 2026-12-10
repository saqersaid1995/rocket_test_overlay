"""Recorder section: saves each launch session to its own folder.

    data/sessions/20261210_141500/
        cam1.mkv ...      camera recordings (full quality, no re-encoding)
        events.log        everything the operator and the system did
        summary.json      which rockets launched and when

The event log is written on its own thread, so a slow disk never slows down
the launch sequence.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

from .. import events


class Recorder:
    def __init__(self, cfg: dict, cameras, pad_name=lambda i: f"Rocket {i + 1}"):
        self.cfg = cfg
        self.cameras = cameras
        self.pad_name = pad_name
        self.base = Path(cfg["directory"])
        self._lock = threading.RLock()
        self._queue: queue.Queue = queue.Queue()
        self.session: Path | None = None
        self.started_at = 0.0
        self.launches: list[tuple[int, float]] = []    # (pad, wall time)
        self._writer: threading.Thread | None = None
        self._stop_timer: threading.Timer | None = None
        self.last_session: dict | None = None
        events.subscribe(self._on_event)

    @property
    def active(self) -> bool:
        return self.session is not None

    # ---------- start / stop ----------
    def start(self, reason: str = "manual") -> Path:
        with self._lock:
            self._cancel_timer()
            if self.session:
                return self.session
            name = datetime.now().strftime("%Y%m%d_%H%M%S")
            self.session = self.base / name
            self.session.mkdir(parents=True, exist_ok=True)
            self.started_at = time.time()
            self.launches = []
            self._queue = queue.Queue()
            self._writer = threading.Thread(target=self._write_loop, args=(self.session, self._queue),
                                            name="recorder", daemon=True)
            self._writer.start()
            for ev in events.recent(limit=500):   # what led up to this recording (arming, etc.)
                if ev["t"] >= self.started_at - 120:
                    self._queue.put(ev)
        self.cameras.start_recording(self.session)
        events.log("RECORDER", f"Recording started ({reason}) → {self.session}")
        return self.session

    def stop(self, reason: str = "manual") -> dict | None:
        with self._lock:
            self._cancel_timer()
            if not self.session:
                return None
            session, q, writer = self.session, self._queue, self._writer
            self.session = None
        self.cameras.stop_recording()
        q.put(None)
        if writer:
            writer.join(timeout=10)
        summary = self._summary(session, reason)
        (session / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        self.last_session = summary
        events.log("RECORDER", f"Recording saved ({reason}): {session.name}")
        return summary

    def stop_after(self, seconds: float, reason: str) -> None:
        with self._lock:
            self._cancel_timer()
            if not self.session:
                return
            self._stop_timer = threading.Timer(seconds, self.stop, args=(reason,))
            self._stop_timer.daemon = True
            self._stop_timer.start()
        events.log("RECORDER", f"Recording will stop in {seconds:.0f} s")

    def _cancel_timer(self) -> None:
        if self._stop_timer:
            self._stop_timer.cancel()
            self._stop_timer = None

    # ---------- launch hooks ----------
    def on_countdown(self, t_zero: float) -> None:
        if self.cfg["auto_record"]:
            self.start("countdown")
        else:
            with self._lock:
                self._cancel_timer()

    def on_fire(self, pad: int, t: float) -> None:
        if self.cfg["auto_record"]:
            self.start("launch")  # no-op if already running
        with self._lock:
            self._cancel_timer()   # keep recording until the whole sequence is over
            if self.session:
                self.launches.append((pad, t))

    def on_safe(self, reason: str) -> None:
        if not (self.cfg["auto_record"] and self.active):
            return
        if self.launches:
            self.stop_after(self.cfg["auto_stop_after_fire_s"], "auto stop after launch")
        elif reason != "disarmed":
            self.stop_after(5, f"abort: {reason}")

    # ---------- data path ----------
    def _on_event(self, ev: dict) -> None:
        if self.session is not None:
            self._queue.put(ev)

    def _write_loop(self, session: Path, q: queue.Queue) -> None:
        with open(session / "events.log", "a", encoding="utf-8") as log:
            while True:
                item = q.get()
                if item is None:
                    break
                stamp = datetime.fromtimestamp(item["t"]).isoformat(timespec="milliseconds")
                log.write(f"{stamp} [{item['level']}] {item['source']}: {item['message']}\n")
                log.flush()

    def _summary(self, session: Path, reason: str) -> dict:
        return {
            "session": session.name,
            "folder": str(session.resolve()),
            "started": datetime.fromtimestamp(self.started_at).isoformat(timespec="seconds"),
            "stopped": datetime.now().isoformat(timespec="seconds"),
            "stop_reason": reason,
            "launches": [{"rocket": self.pad_name(pad), "pad": pad + 1,
                          "time": datetime.fromtimestamp(t).isoformat(timespec="milliseconds"),
                          "t_rel_s": round(t - self.started_at, 3)} for pad, t in self.launches],
            "cameras": [c["id"] for c in self.cameras.snapshot() if c.get("status") != "DISABLED"],
        }

    def snapshot(self) -> dict:
        return {"active": self.active, "session": self.session.name if self.session else None,
                "elapsed_s": round(time.time() - self.started_at) if self.active else None,
                "auto_stop_pending": self._stop_timer is not None, "last": self.last_session}
