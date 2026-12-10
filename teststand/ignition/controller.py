"""Launch section: arming, countdown and firing for up to 4 rockets (pads).

States (one for the whole system)
  SAFE       default. Every output off. Nothing can fire.
  ARMED      operator armed the system. Keep-alives go to the ESP32.
  COUNTDOWN  T-minus running for ONE pad. ABORT at any time returns to SAFE.
  FIRING     that pad's igniter pulse is on (pulse_ms), then back to ARMED
             so the next rocket can be launched.

Each pad has its own fire relay on the ESP32 (pin set in Settings > Launch).
A pad without a pin cannot be launched.

Automatic aborts (system returns to SAFE on its own)
  * ESP32 link lost while ARMED or counting down (live relays, require_link)
  * ESP32 does not confirm ARMED before T-0 (esp32 driver)
  * ARMED with no action for arm_timeout_s
  * ESP32 dead-man: keep-alives stop -> the ESP returns to SAFE by itself
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .. import events

SAFE, ARMED, COUNTDOWN, FIRING = "SAFE", "ARMED", "COUNTDOWN", "FIRING"
MAX_PADS = 4


class IgnitionError(RuntimeError):
    pass


class IgnitionController:
    def __init__(self, cfg: dict, pads: list[dict], driver, link_ok: Callable[[], bool]):
        self.cfg = cfg
        self.pads = pads[:MAX_PADS]
        self.driver = driver
        self.link_ok = link_ok
        self._lock = threading.RLock()
        self.state = SAFE
        self.pad: int | None = None          # pad counting down / firing
        self.armed_at = 0.0
        self.t_zero = 0.0
        self.fire_end = 0.0
        self.last_fire: float | None = None
        self.last_abort_reason: str | None = None
        self.last_abort_t: float | None = None
        self.fired: list[list[float]] = [[] for _ in self.pads]   # launch times per pad
        self._last_keepalive = 0.0
        self._hooks: dict[str, list[Callable[..., None]]] = {"countdown": [], "fire": [], "safe": []}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="launch", daemon=True)

    # ---------- lifecycle ----------
    def start(self) -> None:
        self.driver.safe()
        self._thread.start()
        events.log("LAUNCH", f"Launch control ready ({self.driver.name} driver, "
                             f"{'PHYSICAL OUTPUT' if self.driver.physical else 'no physical output'}, "
                             f"{sum(1 for i in range(len(self.pads)) if self.pad_ready(i))} pad(s) wired)")

    def stop(self) -> None:
        self.abort("system shutdown")
        self._stop.set()

    def on(self, hook: str, fn: Callable[..., None]) -> None:
        self._hooks[hook].append(fn)

    def _emit(self, hook: str, *args) -> None:
        for fn in self._hooks[hook]:
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001 - a hook must never break the sequence
                events.log("LAUNCH", f"{hook} hook error: {exc}", "WARN")

    def _need_link(self) -> bool:
        """Live relays need the ESP32; simulation (training, screen checks) does not."""
        return bool(self.cfg["require_link"]) and self.driver.physical

    # ---------- pads ----------
    def pad_name(self, i: int) -> str:
        return self.pads[i].get("name") or f"Rocket {i + 1}"

    def pad_ready(self, i: int) -> bool:
        """The pad has a fire pin (in simulation every pad works)."""
        if not 0 <= i < len(self.pads):
            return False
        return not self.driver.physical or int(self.pads[i].get("pin", -1)) >= 0

    def pins(self) -> list[int]:
        return [int(p.get("pin", -1)) for p in self.pads] + [-1] * (MAX_PADS - len(self.pads))

    def sync_pins(self) -> bool:
        """Send the pad pins to the ESP32 (only while SAFE)."""
        with self._lock:
            if self.state != SAFE:
                return False
            return self.driver.set_pins(self.pins())

    # ---------- operator commands ----------
    def arm(self) -> None:
        with self._lock:
            if self.state != SAFE:
                raise IgnitionError(f"Cannot ARM from {self.state}")
            if not any(self.pad_ready(i) for i in range(len(self.pads))):
                raise IgnitionError("Cannot ARM: no rocket has a fire pin (Settings > Launch)")
            if self._need_link() and not self.link_ok():
                raise IgnitionError("Cannot ARM: the ESP32 is not connected")
            if not self.driver.arm():
                raise IgnitionError("Cannot ARM: launch controller not reachable")
            self.state = ARMED
            self.armed_at = time.time()
            self._last_keepalive = time.monotonic()
            self.last_abort_reason = None
        events.log("LAUNCH", "SYSTEM ARMED", "WARN")

    def start_countdown(self, pad: int) -> None:
        with self._lock:
            if self.state != ARMED:
                raise IgnitionError("Countdown needs the system ARMED first")
            if not self.pad_ready(pad):
                raise IgnitionError(f"{self.pad_name(pad) if 0 <= pad < len(self.pads) else 'Pad'} has no fire pin")
            self.state = COUNTDOWN
            self.pad = pad
            self.t_zero = time.time() + self.cfg["countdown_s"]
        events.log("LAUNCH", f"COUNTDOWN {self.pad_name(pad)}: T-{self.cfg['countdown_s']} s", "WARN")
        self._emit("countdown", pad, self.t_zero)

    def abort(self, reason: str = "operator ABORT") -> None:
        with self._lock:
            was = self.state
            self.driver.safe()
            self.state = SAFE
            self.pad = None
            if was != SAFE:
                self.last_abort_reason = reason
                self.last_abort_t = time.time()
        if was != SAFE:
            events.log("LAUNCH", f"ABORT → SAFE ({reason})", "ALARM")
            self._emit("safe", reason)

    def disarm(self) -> None:
        with self._lock:
            if self.state == SAFE:
                return
            if self.state != ARMED:
                raise IgnitionError("Use ABORT during a countdown")
            self.driver.safe()
            self.state = SAFE
        events.log("LAUNCH", "Disarmed → SAFE")
        self._emit("safe", "disarmed")

    def test_relay(self, pad: int) -> int:
        """Click one pad's fire relay on its own (bench check, LED only). Only from SAFE."""
        ms = max(50, min(int(self.cfg.get("relay_test_ms", 300)), 1000))
        with self._lock:
            if self.state != SAFE:
                raise IgnitionError("Relay test only when SAFE")
            if not self.pad_ready(pad):
                raise IgnitionError("This rocket has no fire pin")
            if not self.driver.test_relay("fire", ms, pad):
                raise IgnitionError("Relay test failed: the ESP32 is not connected")
        events.log("LAUNCH", f"Relay test: {self.pad_name(pad)} {ms} ms"
                             + ("" if self.driver.physical else " (simulation)"), "WARN")
        return ms

    def reset_launches(self) -> None:
        with self._lock:
            if self.state != SAFE:
                raise IgnitionError("Reset only when SAFE")
            self.fired = [[] for _ in self.pads]
        events.log("LAUNCH", "Launch board reset")

    # ---------- background loop ----------
    def _run(self) -> None:
        while not self._stop.wait(0.02):
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.abort(f"internal error: {exc}")

    def _tick(self) -> None:
        now = time.time()
        abort_reason = None
        fired_pad = None
        with self._lock:
            st = self.state
            if st in (ARMED, COUNTDOWN, FIRING):
                abort_reason = self._check_armed(st, now)
                if abort_reason is None and st == COUNTDOWN and now >= self.t_zero:
                    abort_reason = self._fire_locked(now)
                    if abort_reason is None:
                        fired_pad = self.pad
                elif abort_reason is None and st == FIRING and now >= self.fire_end:
                    self.state = ARMED           # ready for the next rocket
                    self.armed_at = now
                    events.log("LAUNCH", f"{self.pad_name(self.pad)} pulse complete → ARMED")
                    self.pad = None
        if abort_reason:
            self.abort(abort_reason)
        elif fired_pad is not None:
            events.log("LAUNCH", f"LAUNCH — {self.pad_name(fired_pad)} igniter {self.cfg['pulse_ms']} ms", "ALARM")
            self._emit("fire", fired_pad, now)

    def _check_armed(self, st: str, now: float) -> str | None:
        if self._need_link() and not self.link_ok():
            return "ESP32 link lost"
        if st == ARMED and now - self.armed_at > self.cfg["arm_timeout_s"]:
            return "arm timeout"
        if time.monotonic() - self._last_keepalive >= self.cfg["keepalive_ms"] / 1000:
            self._last_keepalive = time.monotonic()
            if not self.driver.keepalive():
                return "lost contact with launch controller"
        return None

    def _fire_locked(self, now: float) -> str | None:
        hw = self.driver.hardware_state()
        if not (hw["confirmed"] and hw["state"] == "ARMED"):
            return f"launch hardware not ARMED at T-0 ({hw['state']})"
        if not self.driver.fire(self.cfg["pulse_ms"], self.pad):
            return "FIRE command could not be sent"
        self.state = FIRING
        self.last_fire = now
        self.fired[self.pad].append(now)
        self.fire_end = now + self.cfg["pulse_ms"] / 1000
        return None

    # ---------- status ----------
    def snapshot(self) -> dict:
        with self._lock:
            now = time.time()
            hw = self.driver.hardware_state()
            esp_pins = hw.get("pins")
            pads = []
            for i, p in enumerate(self.pads):
                pin = int(p.get("pin", -1))
                if self.pad == i and self.state in (COUNTDOWN, FIRING):
                    status = self.state
                elif self.fired[i]:
                    status = "LAUNCHED"
                elif not self.pad_ready(i):
                    status = "NO PIN"
                else:
                    status = "READY"
                pads.append({"index": i, "name": self.pad_name(i), "pin": pin, "status": status,
                             "ready": self.pad_ready(i),
                             "launches": [round(t, 3) for t in self.fired[i]],
                             "esp_pin": esp_pins[i] if esp_pins and i < len(esp_pins) else None})
            return {
                "state": self.state,
                "pad": self.pad,
                "driver": self.driver.name,
                "physical": self.driver.physical,
                "t_minus": round(self.t_zero - now, 2) if self.state == COUNTDOWN else None,
                "countdown_s": self.cfg["countdown_s"],
                "pulse_ms": self.cfg["pulse_ms"],
                "hold_to_start_s": self.cfg["hold_to_start_s"],
                "arm_remaining_s": round(self.cfg["arm_timeout_s"] - (now - self.armed_at), 0)
                if self.state == ARMED else None,
                "last_fire": self.last_fire,
                "last_abort_reason": self.last_abort_reason,
                "last_abort_t": self.last_abort_t,
                "pads": pads,
                "pins_synced": esp_pins is not None and list(esp_pins[:len(self.pads)]) == self.pins()[:len(self.pads)],
                "hardware": hw,
            }
