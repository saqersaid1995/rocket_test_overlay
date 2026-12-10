"""Ignition output drivers.

A driver only moves the command to the hardware. All safety decisions
(arming, countdown, timeouts, aborts) live in controller.py.

  simulation  no physical output at all; for training and screen tests
  esp32       sends IGN_ARM / IGN_FIRE / IGN_SAFE / IGN_PINS frames to the ESP32
              over the Ethernet link. The ESP32 has its own dead-man timer: if
              ARM keep-alives stop, it returns to SAFE. IGN_FIRE carries the
              launch channel ("ch" 0..3), each with its own relay pin.
"""
from __future__ import annotations

import threading
import time


class SimulationDriver:
    name = "simulation"
    physical = False

    def __init__(self):
        self._armed = False
        self._pins = [-1, -1, -1, -1]

    def arm(self) -> bool:
        self._armed = True
        return True

    def keepalive(self) -> bool:
        return self._armed

    def fire(self, pulse_ms: int, ch: int = 0) -> bool:
        return self._armed

    def safe(self) -> None:
        self._armed = False

    def test_relay(self, relay: str, pulse_ms: int, ch: int = 0) -> bool:
        return not self._armed

    def set_pins(self, pins: list[int]) -> bool:
        self._pins = list(pins)
        return True

    def hardware_state(self) -> dict:
        return {"state": "ARMED" if self._armed else "SAFE", "age_s": 0.0, "confirmed": True,
                "module": True, "ads_ready": None, "sd_ready": None, "pins": list(self._pins), "channels": 4}


class Esp32Driver:
    name = "esp32"
    physical = True

    def __init__(self, hub, target: str):
        self.hub = hub
        self.target = target
        self._seq = 0
        self._lock = threading.Lock()
        self._status = {"state": "UNKNOWN", "t": 0.0, "fire_count": None, "ads_ready": None, "sd_ready": None,
                        "pins": None, "channels": None}
        self.on_hello: list = []          # called when the ESP32 (re)connects
        hub.add_frame_listener(self._on_frame)

    def _on_frame(self, msg: dict) -> None:
        if msg.get("type") == "HELLO":
            for fn in self.on_hello:
                fn()
        if msg.get("type") == "IGN_STATUS" and msg.get("device_id") == self.target:
            pins = None
            if isinstance(msg.get("pins"), str):   # firmware with 4 launch channels
                try:
                    pins = [int(x) for x in msg["pins"].split(",")]
                except ValueError:
                    pins = None
            with self._lock:
                self._status = {"state": msg.get("state", "UNKNOWN"), "t": time.time(),
                                "fire_count": msg.get("fire_count"), "ads_ready": msg.get("ads_ready"),
                                "sd_ready": msg.get("sd_ready"), "pins": pins, "channels": msg.get("channels")}

    def _send(self, kind: str, **extra) -> bool:
        with self._lock:
            self._seq += 1
            seq = self._seq
        return self.hub.send({"type": kind, "device_id": "STAND", "target": self.target, "seq": seq, **extra})

    def arm(self) -> bool:
        return self._send("IGN_ARM")

    def keepalive(self) -> bool:
        return self._send("IGN_ARM")

    def fire(self, pulse_ms: int, ch: int = 0) -> bool:
        return self._send("IGN_FIRE", pulse_ms=int(pulse_ms), ch=int(ch))

    def test_relay(self, relay: str, pulse_ms: int, ch: int = 0) -> bool:
        return self._send("IGN_TEST", relay=relay, pulse_ms=int(pulse_ms), ch=int(ch))

    def set_pins(self, pins: list[int]) -> bool:
        pins = (list(pins) + [-1] * 4)[:4]
        return self._send("IGN_PINS", **{f"pin{i}": int(p) for i, p in enumerate(pins)})

    def safe(self) -> None:
        # sent twice: a lost SAFE is the one frame we never want to lose
        self._send("IGN_SAFE")
        self._send("IGN_SAFE")

    def hardware_state(self) -> dict:
        with self._lock:
            st = dict(self._status)
        age = time.time() - st["t"] if st["t"] else None
        return {"state": st["state"], "age_s": None if age is None else round(age, 2),
                "confirmed": age is not None and age < 1.5, "fire_count": st["fire_count"],
                "module": age is not None and age < 5,   # ignition.ino is running on the ESP32
                "ads_ready": st["ads_ready"], "sd_ready": st["sd_ready"],
                "pins": st["pins"], "channels": st["channels"]}


def make_driver(cfg: dict, hub):
    if cfg["driver"] == "esp32":
        return Esp32Driver(hub, cfg["device_id"])
    return SimulationDriver()
