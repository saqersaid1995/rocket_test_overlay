"""Launch section: one launch button fires up to 4 rockets in a timed sequence.

States (one for the whole system)
  SAFE       default. Every output off. Nothing can fire.
  ARMED      operator armed the system. Keep-alives go to the ESP32.
  COUNTDOWN  T-minus running. ABORT at any time returns to SAFE.
  LAUNCHING  T-0 passed: each rocket fires at T+ its own delay (Settings >
             Launch), one relay pulse at a time. When the last rocket has
             fired the system returns to SAFE. ABORT stops the rockets that
             have not fired yet.

Each rocket (pad) has its own fire relay on the ESP32 (pin set in Settings).
In live mode a rocket without a pin is left out of the sequence.

Automatic aborts (system returns to SAFE on its own)
  * ESP32 link lost while ARMED, counting down or launching (live relays, require_link)
  * ESP32 does not confirm ARMED when a rocket is due (esp32 driver)
  * ARMED with no action for arm_timeout_s
  * ESP32 dead-man: keep-alives stop -> the ESP returns to SAFE by itself
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from .. import events

SAFE, ARMED, COUNTDOWN, LAUNCHING = "SAFE", "ARMED", "COUNTDOWN", "LAUNCHING"
FIRING = LAUNCHING          # older name, kept for other modules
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
        self.armed_at = 0.0
        self.t_zero = 0.0
        self.last_fire: float | None = None
        self.last_abort_reason: str | None = None
        self.last_abort_t: float | None = None
        self.fired: list[float | None] = [None] * len(self.pads)   # launch time of each rocket
        self._queue: list[int] = []          # rockets still to fire in this sequence, in order
        self._pulse_end = 0.0                # a relay pulse is on until this time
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
                             f"{len(self.sequence())} rocket(s) in the sequence)")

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

    # ---------- pads ----------
    def pad_name(self, i: int) -> str:
        return self.pads[i].get("name") or f"Rocket {i + 1}"

    def pad_delay(self, i: int) -> float:
        return float(self.pads[i].get("delay_s", 0) or 0)

    def pad_ready(self, i: int) -> bool:
        """The pad has a fire pin (in simulation every pad works)."""
        if not 0 <= i < len(self.pads):
            return False
        return not self.driver.physical or int(self.pads[i].get("pin", -1)) >= 0

    def sequence(self) -> list[int]:
        """Rockets that fire when LAUNCH is pressed, in firing order."""
        return sorted((i for i in range(len(self.pads)) if self.pad_ready(i)), key=lambda i: (self.pad_delay(i), i))

    def pins(self) -> list[int]:
        return [int(p.get("pin", -1)) for p in self.pads] + [-1] * (MAX_PADS - len(self.pads))

    def sync_pins(self) -> bool:
        """Send the pad pins to the ESP32 (only while SAFE)."""
        with self._lock:
            if self.state != SAFE:
                return False
            return self.driver.set_pins(self.pins())

    def _need_link(self) -> bool:
        """Live relays need the ESP32; simulation (training, screen checks) does not."""
        return bool(self.cfg["require_link"]) and self.driver.physical

    # ---------- operator commands ----------
    def arm(self) -> None:
        with self._lock:
            if self.state != SAFE:
                raise IgnitionError(f"Cannot ARM from {self.state}")
            if not self.sequence():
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

    def start_countdown(self) -> None:
        with self._lock:
            if self.state != ARMED:
                raise IgnitionError("Countdown needs the system ARMED first")
            seq = self.sequence()
            if not seq:
                raise IgnitionError("No rocket has a fire pin")
            self.state = COUNTDOWN
            self.t_zero = time.time() + self.cfg["countdown_s"]
            self._queue = seq
            self._pulse_end = 0.0
            self.fired = [None] * len(self.pads)
        plan = ", ".join(f"{self.pad_name(i)} T+{self.pad_delay(i):g}s" for i in seq)
        events.log("LAUNCH", f"COUNTDOWN T-{self.cfg['countdown_s']} s — {plan}", "WARN")
        self._emit("countdown", self.t_zero)

    def abort(self, reason: str = "operator ABORT") -> None:
        with self._lock:
            was = self.state
            self.driver.safe()
            self.state = SAFE
            left = [self.pad_name(i) for i in self._queue] if was in (COUNTDOWN, LAUNCHING) else []
            self._queue = []
            if was != SAFE:
                self.last_abort_reason = reason
                self.last_abort_t = time.time()
        if was != SAFE:
            events.log("LAUNCH", f"ABORT → SAFE ({reason})" + (f" — not launched: {', '.join(left)}" if left else ""),
                       "ALARM")
            self._emit("safe", reason)

    def disarm(self) -> None:
        with self._lock:
            if self.state == SAFE:
                return
            if self.state != ARMED:
                raise IgnitionError("Use ABORT during the countdown or the launch")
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

    # ---------- background loop ----------
    def _run(self) -> None:
        while not self._stop.wait(0.01):
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.abort(f"internal error: {exc}")

    def _tick(self) -> None:
        now = time.time()
        abort_reason = None
        fired_pad = None
        done = False
        with self._lock:
            st = self.state
            if st in (ARMED, COUNTDOWN, LAUNCHING):
                abort_reason = self._check_armed(st, now)
            if abort_reason is None and st == COUNTDOWN and now >= self.t_zero:
                self.state = st = LAUNCHING
            if abort_reason is None and st == LAUNCHING and now >= self._pulse_end:
                if self._queue and now >= self.t_zero + self.pad_delay(self._queue[0]):
                    pad = self._queue[0]
                    abort_reason, ok = self._fire_locked(pad, now)
                    if ok:
                        self._queue.pop(0)
                        fired_pad = pad
                elif not self._queue:
                    self.driver.safe()
                    self.state = SAFE
                    done = True
        if abort_reason:
            self.abort(abort_reason)
        elif fired_pad is not None:
            events.log("LAUNCH", f"LIFTOFF — {self.pad_name(fired_pad)} "
                                 f"(T+{now - self.t_zero:.1f} s, igniter {self.cfg['pulse_ms']} ms)", "ALARM")
            self._emit("fire", fired_pad, now)
        elif done:
            events.log("LAUNCH", "Launch sequence complete → SAFE")
            self._emit("safe", "sequence complete")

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

    def _fire_locked(self, pad: int, now: float) -> tuple[str | None, bool]:
        """(abort reason, fired)."""
        hw = self.driver.hardware_state()
        if not (hw["confirmed"] and hw["state"] == "ARMED"):
            if self._pulse_end and now - self._pulse_end < 1.0:
                return None, False   # the ESP32 is still reporting the end of the last pulse: next tick
            return f"launch hardware not ARMED when {self.pad_name(pad)} was due ({hw['state']})", False
        if not self.driver.fire(self.cfg["pulse_ms"], pad):
            return f"FIRE command for {self.pad_name(pad)} could not be sent", False
        self.last_fire = now
        self.fired[pad] = now
        self._pulse_end = now + self.cfg["pulse_ms"] / 1000 + 0.15
        return None, True

    # ---------- status ----------
    def snapshot(self) -> dict:
        with self._lock:
            now = time.time()
            hw = self.driver.hardware_state()
            esp_pins = hw.get("pins")
            running = self.state in (COUNTDOWN, LAUNCHING)
            pads = []
            for i, p in enumerate(self.pads):
                pin = int(p.get("pin", -1))
                if self.fired[i] is not None:
                    status = "LAUNCHED"
                elif running and i in self._queue:
                    status = "NEXT" if self._queue[0] == i else "SCHEDULED"
                elif not self.pad_ready(i):
                    status = "NO PIN"
                else:
                    status = "READY"
                pads.append({"index": i, "name": self.pad_name(i), "pin": pin, "status": status,
                             "ready": self.pad_ready(i), "delay_s": self.pad_delay(i),
                             "launches": [round(self.fired[i], 3)] if self.fired[i] is not None else [],
                             "esp_pin": esp_pins[i] if esp_pins and i < len(esp_pins) else None})
            return {
                "state": self.state,
                "pad": self._queue[0] if running and self._queue else None,
                "t_zero": round(self.t_zero, 3) if running or any(f is not None for f in self.fired) else None,
                "driver": self.driver.name,
                "physical": self.driver.physical,
                "t_minus": round(self.t_zero - now, 2) if self.state == COUNTDOWN else None,
                "countdown_s": self.cfg["countdown_s"],
                "pulse_ms": self.cfg["pulse_ms"],
                "hold_to_start_s": self.cfg["hold_to_start_s"],
                "sequence": self.sequence(),
                "arm_remaining_s": round(self.cfg["arm_timeout_s"] - (now - self.armed_at), 0)
                if self.state == ARMED else None,
                "last_fire": self.last_fire,
                "last_abort_reason": self.last_abort_reason,
                "last_abort_t": self.last_abort_t,
                "pads": pads,
                "pins_synced": esp_pins is not None and list(esp_pins[:len(self.pads)]) == self.pins()[:len(self.pads)],
                "hardware": hw,
            }
