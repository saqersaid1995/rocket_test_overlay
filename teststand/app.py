"""Start LCS STELLAR, the launch control console.

    python -m teststand.app --config config.yaml

Wiring between the sections happens here and only here:

    telemetry  → launch   (ESP32 link OK?)
    launch     → recorder (countdown/launch/abort → start/stop recording)
    recorder   → cameras  (start/stop video files)
    web        → all of them (status + operator commands, audience screen)
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from . import events, updater
from .cameras.camera import CameraBank
from .config import load_config
from .ignition.controller import IgnitionController
from .ignition.drivers import make_driver
from .recorder.session import Recorder
from .telemetry.receiver import TelemetryHub


class System:
    def __init__(self, cfg: dict, cfg_path: str | Path | None = None):
        self.cfg = cfg
        self.cfg_path = Path(cfg_path) if cfg_path else Path("config.yaml")
        self.hub = TelemetryHub(cfg["telemetry"])
        self.cameras = CameraBank(cfg["cameras"])
        driver = make_driver(cfg["ignition"], self.hub)
        self.ignition = IgnitionController(cfg["ignition"], cfg["launch"]["pads"], driver, self.hub.link_ok)
        self.recorder = Recorder(cfg["recorder"], self.cameras, self.ignition.pad_name)
        self.ignition.on("countdown", self.recorder.on_countdown)
        self.ignition.on("fire", self.recorder.on_fire)
        self.ignition.on("safe", self.recorder.on_safe)
        if hasattr(driver, "on_hello"):          # ESP32 (re)connected: give it the pad pins
            driver.on_hello.append(lambda: threading.Timer(0.5, self.ignition.sync_pins).start())
        from .firmware import FirmwareManager
        data_dir = Path(cfg["recorder"]["directory"]).resolve().parent
        self.firmware = FirmwareManager(cfg["firmware"], data_dir, self.hub)
        from .hardware import HardwareMonitor
        self.hardware = HardwareMonitor(self.hub)
        from .layout import Layout
        self.layout = Layout(data_dir / "layout.json",
                             lambda: [c["id"] for c in self.cameras.snapshot() if c.get("status") != "DISABLED"])
        from .screen import Screen
        self.screen = Screen(data_dir)

    def start(self) -> None:
        self.hub.start()
        self.ignition.start()
        self.cameras.start()

    def stop(self) -> None:
        self.ignition.stop()
        self.recorder.stop("shutdown")
        self.cameras.stop()
        self.hub.stop()


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


def _wait_for_ports(ports: list[int], timeout: float = 20) -> None:
    """After an update-restart, wait until the old process has released its ports."""
    end = time.time() + timeout
    while time.time() < end and not all(_port_free(p) for p in ports):
        time.sleep(0.25)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="LCS STELLAR - launch control console")
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--port", type=int, help="web port (overrides config)")
    parser.add_argument("--log", help="write console output to this file (used by the desktop launcher)")
    args = parser.parse_args(argv)

    if args.log:
        Path(args.log).parent.mkdir(parents=True, exist_ok=True)
        log_file = open(args.log, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log_file
    elif sys.stdout is None:  # started with pythonw and no log file
        sys.stdout = sys.stderr = open(os.devnull, "w")

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"[!] {cfg_path} not found — running with defaults (simulation ignition, no cameras).")
        print("    Copy config.example.yaml to config.yaml and edit it.")
    cfg = load_config(cfg_path)
    if args.port:
        cfg["web"]["port"] = args.port

    if os.environ.pop("SFT_WAIT_FOR_PORTS", None):
        _wait_for_ports([cfg["web"]["port"], cfg["telemetry"]["listen_port"]])

    system = System(cfg, cfg_path)
    system.start()

    from .web.server import create_app
    app = create_app(system)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)

    def shutdown(*_):
        events.log("SYSTEM", "Shutting down")
        system.stop()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    ign = cfg["ignition"]
    print(f"\n  LCS STELLAR {updater.version()} - Stellar Kinetics launch control")
    print(f"  Console:    http://localhost:{cfg['web']['port']}")
    print(f"  Audience:   http://<this PC's IP>:{cfg['web']['port']}/live")
    print(f"  Telemetry:  waiting for ESP32 on TCP port {cfg['telemetry']['listen_port']}")
    print(f"  Launch:     {ign['driver'].upper()} driver"
          + ("  (PHYSICAL OUTPUT)" if ign["driver"] == "esp32" else "  (no physical output)"))
    print(f"  Cameras:    {len(cfg['cameras'])}\n")
    events.log("SYSTEM", f"LCS STELLAR {updater.version()} started")
    app.run(host=cfg["web"]["host"], port=cfg["web"]["port"], threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()
