"""What the audience screens show: the live cameras, or video clips from this PC.

The operator picks it on the console. Clips are kept in data/media; the
playlist is the clips the operator ticked, in list order. The audience screens
play the playlist in a loop (one clip = that clip over and over) until the
operator switches to LIVE. Kept in data/screen.json so it survives a restart.
"""
from __future__ import annotations

import json
import re
import threading
from pathlib import Path

VIDEO_EXT = {".mp4", ".m4v", ".webm", ".mov"}
SOURCES = ("live", "clips")


def clean_name(name: str) -> str:
    name = Path(str(name).replace("\\", "/")).name
    name = re.sub(r'[<>:"/|?*\x00-\x1f]', "_", name).strip(" .")
    return name[:120]


class Screen:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir) / "media"
        self.path = Path(data_dir) / "screen.json"
        self._lock = threading.Lock()
        self.source = "live"
        self.playlist: list[str] = []
        self.order: list[str] = []
        self.audio = ""       # camera whose sound plays: id, "off", or "" = the main slot's camera
        self.rev = 0
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.source = data.get("source") if data.get("source") in SOURCES else "live"
            self.playlist = [str(n) for n in data.get("playlist") or []]
            self.order = [str(n) for n in data.get("order") or []]
            self.audio = str(data.get("audio") or "")
        except (OSError, ValueError):
            pass

    # ----- files -----
    def files(self) -> list[dict]:
        found = {}
        if self.dir.is_dir():
            for p in self.dir.iterdir():
                if p.is_file() and p.suffix.lower() in VIDEO_EXT:
                    found[p.name] = p.stat().st_size
        names = [n for n in self.order if n in found] + sorted(n for n in found if n not in self.order)
        return [{"name": n, "size": found[n], "on": n in self.playlist} for n in names]

    def file_path(self, name: str) -> Path | None:
        p = self.dir / clean_name(name)
        return p if p.is_file() and p.suffix.lower() in VIDEO_EXT else None

    def add(self, filename: str, save) -> str:
        """save(path) writes the upload. Returns the stored name."""
        name = clean_name(filename)
        stem, ext = Path(name).stem or "clip", Path(name).suffix.lower()
        if ext not in VIDEO_EXT:
            raise ValueError("Use an MP4, M4V, WEBM or MOV video")
        self.dir.mkdir(parents=True, exist_ok=True)
        final, i = f"{stem}{ext}", 2
        while (self.dir / final).exists():
            final, i = f"{stem} ({i}){ext}", i + 1
        save(str(self.dir / final))
        with self._lock:
            self.order = [f["name"] for f in self.files()]
            if final not in self.order:
                self.order.append(final)
            self.playlist.append(final)      # a new clip goes on the playlist
            self._save()
        return final

    def remove(self, name: str) -> None:
        p = self.file_path(name)
        with self._lock:
            if p:
                p.unlink()
            self.playlist = [n for n in self.playlist if n != name]
            self.order = [n for n in self.order if n != name]
            self._save()

    # ----- operator choices -----
    def set(self, source: str | None = None, playlist: list | None = None, order: list | None = None,
            audio: str | None = None) -> dict:
        with self._lock:
            if audio is not None:
                self.audio = str(audio)[:64]
            if source is not None:
                if source not in SOURCES:
                    raise ValueError(f"unknown source {source!r}")
                self.source = source
            have = {f["name"] for f in self.files()}
            if order is not None:
                self.order = [str(n) for n in order if str(n) in have]
            if playlist is not None:
                on = {str(n) for n in playlist}
                names = [f["name"] for f in self.files()]
                self.playlist = [n for n in names if n in on]
            self._save()
            return self.snapshot()

    def _save(self) -> None:
        self.rev += 1
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"source": self.source, "playlist": self.playlist,
                                             "order": self.order, "audio": self.audio}), encoding="utf-8")
        except OSError:
            pass

    def snapshot(self) -> dict:
        files = self.files()
        playing = [f["name"] for f in files if f["on"]]   # playlist in list order
        return {"source": self.source, "playlist": playing, "files": files, "audio": self.audio, "rev": self.rev}
