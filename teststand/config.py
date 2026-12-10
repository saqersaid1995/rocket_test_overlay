"""Load the LCS STELLAR configuration (config.yaml) with safe defaults.

Every section reads only its own block of the config, so a mistake in the
camera block can never change how ignition or telemetry behaves.
"""
from __future__ import annotations

import copy
from pathlib import Path

import yaml

DEFAULTS: dict = {
    "web": {"host": "0.0.0.0", "port": 5070},   # other PCs on the network may open /live only
    "telemetry": {
        "listen_host": "0.0.0.0",
        "listen_port": 9100,          # ESP32 connects to this port (receiver_port on the ESP)
        "device_id": "PT-01",
        "pressure_channel": "pressure_mbar",
        "pressure_scale": 0.001,
        "stale_after_s": 2.0,         # no frame from the ESP32 for this long = link LOST
        "esp_ip": "192.168.1.50",     # ESP32 Ethernet address (used by System check)
        "history_s": 60,
    },
    "ignition": {
        "driver": "simulation",       # "simulation" or "esp32"
        "device_id": "PT-01",
        "countdown_s": 10,
        "pulse_ms": 1000,             # igniter on-time, firmware caps at 3000 ms
        "hold_to_start_s": 1.5,       # operator must hold LAUNCH this long
        "arm_timeout_s": 300,         # armed but idle -> back to SAFE
        "keepalive_ms": 300,          # ARM keep-alive sent to the ESP
        "require_link": True,         # cannot ARM without the ESP32 connected
        "relay_test_ms": 300,         # relay test click length (max 1000)
    },
    "launch": {
        # planned launch time (this PC's local time, e.g. "2026-12-15T07:00"); "" = none.
        # The screens count down to it and hold at T-10 s until LAUNCH is pressed.
        "planned_at": "",
        # pin = ESP32 GPIO of that rocket's fire relay (-1 = not wired)
        # delay_s = when it fires after T-0 (one LAUNCH button fires them all in order)
        "pads": [
            {"name": "Rocket 1", "pin": 15, "delay_s": 0},
            {"name": "Rocket 2", "pin": -1, "delay_s": 5},
            {"name": "Rocket 3", "pin": -1, "delay_s": 10},
            {"name": "Rocket 4", "pin": -1, "delay_s": 15},
        ],
    },
    "audience": {
        "title": "STELLAR KINETICS — LAUNCH",   # shown on the audience screen
    },
    "recorder": {
        "directory": "data/sessions",
        "auto_record": True,          # countdown start -> start recording
        "auto_stop_after_fire_s": 30, # stop this long after the last launch
    },
    "firmware": {
        "fqbn": "esp32:esp32:esp32",  # board for arduino-cli (ESP32 Dev Module)
        "sketch": "esp32_pressure_ota",
    },
    "cameras": [],
}

ALLOWED_PINS = [-1, 2, 4, 13, 14, 15, 16, 17]     # same list as the ESP32 firmware


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_user_config(path: str | Path | None) -> dict:
    """The settings exactly as written in config.yaml (no defaults added)."""
    if path and Path(path).exists():
        return yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return {}


def validate(data: dict) -> dict:
    """Merge with defaults, check and complete the settings. Raises ValueError."""
    from .cameras.discovery import PRESETS, build_url

    cfg = _merge(DEFAULTS, data or {})
    cfg["cameras"] = [dict(c) for c in (data or {}).get("cameras") or []]
    ign = cfg["ignition"]
    ign["countdown_s"] = max(3, int(ign["countdown_s"]))
    ign["pulse_ms"] = max(100, min(int(ign["pulse_ms"]), 3000))
    ign["relay_test_ms"] = max(50, min(int(ign.get("relay_test_ms", 300)), 1000))
    if ign["driver"] not in ("simulation", "esp32"):
        raise ValueError(f"ignition.driver must be 'simulation' or 'esp32', got {ign['driver']!r}")
    pads = (data or {}).get("launch", {}).get("pads") or DEFAULTS["launch"]["pads"]
    if not 1 <= len(pads) <= 4:
        raise ValueError("Launch: 1 to 4 rockets")
    clean, used = [], set()
    for i, pad in enumerate(pads):
        name = str(pad.get("name") or f"Rocket {i + 1}").strip()[:24] or f"Rocket {i + 1}"
        pin = int(pad.get("pin", -1) if pad.get("pin") not in (None, "") else -1)
        if pin not in ALLOWED_PINS:
            raise ValueError(f"Launch: GPIO {pin} cannot be a fire pin (use {', '.join(map(str, ALLOWED_PINS[1:]))})")
        if pin >= 0 and pin in used:
            raise ValueError(f"Launch: GPIO {pin} is used by two rockets")
        used.add(pin)
        delay = float(pad.get("delay_s") if pad.get("delay_s") not in (None, "") else 5 * i)
        if not 0 <= delay <= 600:
            raise ValueError(f"Launch: {name} must fire between T+0 and T+600 s")
        clean.append({"name": name, "pin": pin, "delay_s": round(delay, 2)})
    gap = int(cfg["ignition"]["pulse_ms"]) / 1000 + 0.5     # one relay pulse at a time
    times = sorted((p["delay_s"], p["name"]) for p in clean)
    for (t1, n1), (t2, n2) in zip(times, times[1:]):
        if t2 - t1 < gap:
            raise ValueError(f"Launch: {n1} (T+{t1:g}) and {n2} (T+{t2:g}) are too close — "
                             f"leave at least {gap:g} s between rockets (igniter pulse + 0.5 s)")
    cfg["launch"]["pads"] = clean
    planned = str(cfg["launch"].get("planned_at") or "").strip()
    if planned:
        from datetime import datetime
        try:
            datetime.fromisoformat(planned)
        except ValueError:
            raise ValueError(f"Launch: planned time {planned!r} is not a date and time") from None
    cfg["launch"]["planned_at"] = planned
    port = int(cfg["telemetry"]["listen_port"])
    if not 0 <= port <= 65535:   # 0 = any free port (tests)
        raise ValueError("telemetry.listen_port must be 1-65535")
    ids = set()
    for i, cam in enumerate(cfg["cameras"]):
        cam.setdefault("id", f"cam{i + 1}")
        if cam["id"] in ids:
            cam["id"] = f"cam{i + 1}_{len(ids)}"
        ids.add(cam["id"])
        cam.setdefault("name", cam["id"].upper())
        if cam.get("ip"):   # simple form from the Settings page
            main, sub = PRESETS.get(cam.get("brand") or "generic", PRESETS["generic"])
            args = (cam["ip"], cam.get("user", ""), cam.get("password", ""), int(cam.get("port") or 554))
            cam["record_url"] = build_url(*args, cam.get("record_path") or main)
            cam["preview_url"] = build_url(*args, cam.get("preview_path") or sub)
        cam.setdefault("url", cam.get("preview_url") or cam.get("record_url"))
        if not cam.get("url"):
            raise ValueError(f"camera {cam['name']} needs an IP address or a URL")
    return cfg


def planned_epoch(cfg: dict) -> float | None:
    """The planned launch time as a Unix time (local time of this PC), or None."""
    from datetime import datetime
    text = (cfg.get("launch") or {}).get("planned_at") or ""
    try:
        return datetime.fromisoformat(text).timestamp() if text else None
    except ValueError:
        return None


def load_config(path: str | Path | None = None) -> dict:
    return validate(load_user_config(path))


def save_user_config(path: str | Path, data: dict) -> None:
    """Write config.yaml (keeps one backup as config.yaml.bak)."""
    validate(data)  # never write settings that would not load
    path = Path(path)
    if path.exists():
        path.with_suffix(path.suffix + ".bak").write_bytes(path.read_bytes())
    text = ("# LCS STELLAR settings — edited from the Settings page.\n"
            "# See config.example.yaml for every option with comments.\n\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False))
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)
