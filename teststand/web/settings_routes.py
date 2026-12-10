"""Settings page, System check and relay test API.

Settings are written to config.yaml and the console restarts (about 5 s) so every
section starts cleanly with the new values. Saving is refused unless launch
control is SAFE and nothing is recording.
"""
from __future__ import annotations

import base64
import copy
import threading
import time

from flask import jsonify, render_template, request

from .. import diagnostics, events, updater
from ..cameras import discovery
from ..config import planned_epoch, load_user_config, save_user_config, validate
from ..ignition.controller import IgnitionError

EDITABLE = {
    "telemetry": {"esp_ip": str, "listen_port": int, "device_id": str},
    "ignition": {"driver": str, "countdown_s": int, "pulse_ms": int, "hold_to_start_s": float,
                 "arm_timeout_s": int, "relay_test_ms": int},
    "recorder": {"directory": str, "auto_record": bool, "auto_stop_after_fire_s": int},
    "audience": {"title": str},
}
CAMERA_FIELDS = {"id": str, "name": str, "enabled": bool, "ip": str, "user": str, "password": str,
                 "port": int, "brand": str, "record_path": str, "preview_path": str,
                 "url": str, "record_url": str, "preview_url": str,
                 "preview_width": int, "preview_fps": int}


def _coerce(kind, value):
    if kind is bool:
        return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
    if value in (None, ""):
        return None
    return kind(value)


def register(app, system) -> None:
    def ok(**extra):
        return jsonify(ok=True, **extra)

    def fail(message: str, code: int = 409):
        return jsonify(ok=False, error=message), code

    def busy() -> str | None:
        if system.ignition.state != "SAFE":
            return "Launch control must be SAFE"
        if system.recorder.active:
            return "Stop the recording first"
        return None

    # ---------------- pages ----------------
    @app.get("/settings")
    def settings_page():
        return render_template("settings.html", version=updater.version(),
                               presets=discovery.PRESET_LABELS)

    # ---------------- settings ----------------
    @app.get("/api/settings")
    def get_settings():
        cfg = system.cfg
        data = {sec: {k: cfg[sec].get(k) for k in fields} for sec, fields in EDITABLE.items()}
        user = load_user_config(system.cfg_path)
        cams = []
        for cam in user.get("cameras") or []:
            c = {k: cam.get(k) for k in CAMERA_FIELDS if cam.get(k) is not None}
            c.setdefault("enabled", True)
            if c.get("password"):
                c["password"] = "********"   # never sent back to the page
            cams.append(c)
        data["cameras"] = cams
        data["launch"] = {"pads": cfg["launch"]["pads"], "planned_at": cfg["launch"]["planned_at"]}
        from ..config import ALLOWED_PINS
        data["allowed_pins"] = ALLOWED_PINS
        from ..diagnostics import local_ip_towards
        data["pc_ip"] = local_ip_towards(cfg["telemetry"].get("esp_ip") or "192.168.1.50")
        return ok(settings=data)

    @app.post("/api/settings")
    def save_settings():
        reason = busy()
        if reason:
            return fail(f"Cannot save now: {reason}")
        body = request.get_json(silent=True) or {}
        user = copy.deepcopy(load_user_config(system.cfg_path))
        old_cams = {c.get("id"): c for c in user.get("cameras") or []}
        try:
            for sec, fields in EDITABLE.items():
                if sec in body:
                    target = user.setdefault(sec, {}) or {}
                    user[sec] = target
                    for key, kind in fields.items():
                        if key in body[sec]:
                            val = _coerce(kind, body[sec][key])
                            if val is not None:
                                target[key] = val
            if "cameras" in body:
                cams = []
                for raw in body["cameras"]:
                    cam = {}
                    for key, kind in CAMERA_FIELDS.items():
                        if key in raw:
                            val = _coerce(kind, raw[key])
                            if val not in (None, ""):
                                cam[key] = val
                    if cam.get("password") == "********":   # unchanged password
                        prev = old_cams.get(cam.get("id")) or {}
                        if prev.get("password"):
                            cam["password"] = prev["password"]
                        else:
                            cam.pop("password")
                    if cam.get("ip"):   # simple form wins over old full URLs
                        for k in ("url", "record_url", "preview_url"):
                            cam.pop(k, None)
                    cams.append(cam)
                user["cameras"] = cams
            if "launch" in body:
                pads = []
                for i, raw in enumerate((body["launch"] or {}).get("pads") or []):
                    pin = raw.get("pin")
                    delay = raw.get("delay_s")
                    pads.append({"name": str(raw.get("name") or f"Rocket {i + 1}").strip()[:24],
                                 "pin": int(pin) if pin not in (None, "") else -1,
                                 "delay_s": float(delay) if delay not in (None, "") else 5 * i})
                planned = str((body["launch"] or {}).get("planned_at") or "").strip()
                user["launch"] = {"pads": pads, "planned_at": planned}
            checked = validate(user)
            if "launch" in body:
                t, before = planned_epoch(checked), planned_epoch(system.cfg)
                changed = t is not None and (before is None or abs(t - before) >= 60)
                if changed and t <= time.time():
                    return fail("The planned launch time has already passed. Pick a later time.", 400)
        except (ValueError, TypeError) as exc:
            return fail(f"Invalid setting: {exc}", 400)
        save_user_config(system.cfg_path, user)
        events.log("SETTINGS", "Settings saved — restarting")
        updater.restart_later(on_exit=system.stop)
        return ok(restarting=True)

    # ---------------- cameras ----------------
    @app.post("/api/cameras/test")
    def camera_test():
        body = request.get_json(silent=True) or {}
        try:
            if body.get("ip"):
                if body.get("password") == "********":
                    prev = next((c for c in load_user_config(system.cfg_path).get("cameras") or []
                                 if c.get("id") == body.get("id")), {})
                    body["password"] = prev.get("password", "")
                cfg = validate({"cameras": [{k: body.get(k) for k in CAMERA_FIELDS if body.get(k) not in (None, "")}]})
                cam = cfg["cameras"][0]
                url = cam["preview_url"] if body.get("which") != "record" else cam["record_url"]
            else:
                url = body.get("url") or ""
            if not url:
                return fail("Enter an IP address or a URL", 400)
        except (ValueError, TypeError) as exc:
            return fail(str(exc), 400)
        t0 = time.time()
        frame, err = discovery.grab_frame(url)
        if frame is None:
            return fail(err, 502)
        return ok(image="data:image/jpeg;base64," + base64.b64encode(frame).decode(),
                  seconds=round(time.time() - t0, 1), url=discovery.mask_url(url))

    @app.post("/api/cameras/scan")
    def camera_scan():
        return ok(found=discovery.scan())

    # ---------------- system check ----------------
    @app.get("/api/check")
    def system_check():
        checks = diagnostics.run_all(system)
        return ok(checks=checks, summary=diagnostics.summary(checks))

    @app.post("/api/check/fix-firewall")
    def fix_firewall():
        result = {}

        def work():
            result["msg"] = diagnostics.fix_firewall(int(system.cfg["telemetry"]["listen_port"]),
                                                     int(system.cfg["web"]["port"]))

        t = threading.Thread(target=work)
        t.start()
        t.join(130)
        msg = result.get("msg", "Timed out waiting for the Windows prompt")
        events.log("SYSTEM", msg)
        return ok(message=msg)

    @app.post("/api/check/set-ethernet")
    def set_ethernet():
        body = request.get_json(silent=True) or {}
        adapter, ip, action = str(body.get("adapter", "")), str(body.get("ip", "")), body.get("action", "static")
        if not adapter:
            return fail("Missing adapter", 400)
        result = {}

        def work():
            result["msg"] = (diagnostics.restore_dhcp(adapter) if action == "dhcp"
                             else diagnostics.set_ethernet_ip(adapter, ip))

        t = threading.Thread(target=work)
        t.start()
        t.join(150)
        msg = result.get("msg", "Timed out waiting for the Windows prompt")
        events.log("SYSTEM", msg)
        return ok(message=msg)

    @app.get("/api/network/adapters")
    def adapters():
        return ok(adapters=diagnostics.network_adapters())

    @app.post("/api/cameras/onvif")
    def camera_onvif():
        from ..cameras import onvif
        body = request.get_json(silent=True) or {}
        ip = str(body.get("ip", "")).strip()
        if not ip:
            return fail("Enter the camera IP", 400)
        return ok(**onvif.probe(ip, str(body.get("user", "")), str(body.get("password", "")),
                                body.get("onvif_url") or None))

    def _cam_login(body: dict) -> tuple[str, str, str]:
        ip, user, pw = str(body.get("ip", "")).strip(), str(body.get("user", "")), str(body.get("password", ""))
        if pw in ("", "********"):
            prev = next((c for c in load_user_config(system.cfg_path).get("cameras") or []
                         if c.get("id") == body.get("id")), {})
            pw = prev.get("password", "")
            ip = ip or prev.get("ip", "")
            user = user or prev.get("user", "")
        if not ip:
            raise ValueError("Enter the camera IP")
        return ip, user, pw

    @app.post("/api/cameras/device/read")
    def camera_device_read():
        from ..cameras import hikvision
        try:
            ip, user, pw = _cam_login(request.get_json(silent=True) or {})
            return ok(**hikvision.read(ip, user, pw))
        except (ValueError, hikvision.CameraError) as exc:
            return fail(str(exc), 502)

    @app.post("/api/cameras/device/apply")
    def camera_device_apply():
        from ..cameras import hikvision
        body = request.get_json(silent=True) or {}
        if system.recorder.active:
            return fail("Stop the recording first")
        try:
            ip, user, pw = _cam_login(body)
            done = hikvision.apply(ip, user, pw, body.get("changes") or {})
        except (ValueError, hikvision.CameraError) as exc:
            return fail(str(exc), 502)
        events.log("CAMERA", f"Camera {ip} settings changed: {', '.join(done) or 'nothing'}")
        return ok(done=done)
