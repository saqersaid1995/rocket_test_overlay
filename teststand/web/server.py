"""Web section: the operator console, the audience screen and a small JSON API.

The web layer only forwards operator commands to the other sections and shows
their status. It has no launch logic of its own.

Who may do what
  this PC (localhost)       everything: console, settings, launch commands
  any other device          the audience screen only (/live, its status feed
                            and the camera video). Every other request: 403.

Console watchdog: the console polls /api/state ~10 times per second. If the
system is ARMED or counting down and no console has polled for 3 seconds
(browser closed, laptop asleep), the launch sequence is aborted to SAFE.
Audience screens poll /api/live, which does not count as the console.
"""
from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time

from flask import Flask, Response, abort, jsonify, render_template, request, send_file

from .. import events, updater
from ..config import planned_epoch
from ..ignition.controller import ARMED, COUNTDOWN, FIRING, IgnitionError

CONSOLE_TIMEOUT_S = 3.0


def create_app(system) -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False
    last_poll = {"t": time.time()}

    def watchdog():
        while True:
            time.sleep(0.25)
            if system.ignition.state in (ARMED, COUNTDOWN, FIRING) and time.time() - last_poll["t"] > CONSOLE_TIMEOUT_S:
                system.ignition.abort("operator console lost contact")

    threading.Thread(target=watchdog, name="console-watchdog", daemon=True).start()

    def ok(**extra):
        return jsonify(ok=True, **extra)

    def fail(message: str, code: int = 409):
        return jsonify(ok=False, error=message), code

    # ----- who may do what -----
    REMOTE_OK = ("/live", "/api/live", "/camera/", "/media/", "/static/", "/favicon.ico")

    def _is_local(addr: str | None) -> bool:
        try:
            return ipaddress.ip_address((addr or "").split("%")[0]).is_loopback
        except ValueError:
            return False

    @app.before_request
    def only_audience_from_outside():
        if _is_local(request.remote_addr):
            return None
        if request.method == "GET" and request.path.startswith(REMOTE_OK):
            return None
        if request.path == "/":
            from flask import redirect
            return redirect("/live")
        return jsonify(ok=False, error="This screen is view-only. Control is on the launch PC."), 403

    aud_cache = {"t": 0.0, "urls": []}

    def audience_urls() -> list[str]:
        """Addresses other screens can use to open /live (refreshed every 20 s)."""
        if time.time() - aud_cache["t"] < 20:
            return aud_cache["urls"]
        ips = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
        for target in (system.cfg["telemetry"].get("esp_ip") or "192.168.1.50", "8.8.8.8"):
            try:   # the address this PC uses towards that network (no packet is sent)
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
                    so.connect((target, 9))
                    ips.add(so.getsockname()[0])
            except OSError:
                pass
        port = system.cfg["web"]["port"]
        good = sorted(ip for ip in ips if not ip.startswith(("127.", "169.254.", "0.")))
        aud_cache.update(t=time.time(), urls=[f"http://{ip}:{port}/live" for ip in good])
        return aud_cache["urls"]

    @app.get("/")
    def console():
        return render_template("console.html", cameras=system.cameras.snapshot(), cfg=system.cfg,
                               version=updater.version())

    @app.get("/live")
    def live():
        return render_template("live.html", cameras=system.cameras.snapshot(), cfg=system.cfg,
                               version=updater.version())

    def _live_state() -> dict:
        ign = system.ignition.snapshot()
        return {
            "server_time": time.time(),
            "title": system.cfg["audience"]["title"],
            "planned_t": planned_epoch(system.cfg),
            "state": ign["state"], "pad": ign["pad"], "t_minus": ign["t_minus"], "t_zero": ign["t_zero"],
            "countdown_s": ign["countdown_s"],
            "pads": [{k: p[k] for k in ("index", "name", "status", "launches", "delay_s", "ready")} for p in ign["pads"]],
            "layout": system.layout.snapshot(),
            "cameras": [{k: c.get(k) for k in ("id", "name", "status", "mime")} for c in system.cameras.snapshot()],
            "recording": system.recorder.active,
            "screen": {k: v for k, v in system.screen.snapshot().items() if k != "files"},
        }

    @app.get("/api/live")
    def live_state():
        return jsonify(_live_state())

    @app.get("/api/state")
    def state():
        last_poll["t"] = time.time()
        after = int(request.args.get("events_after", 0))
        return jsonify(
            server_time=time.time(),
            telemetry=system.hub.snapshot(),
            ignition=system.ignition.snapshot(),
            recorder=system.recorder.snapshot(),
            cameras=system.cameras.snapshot(),
            layout=system.layout.snapshot(),
            screen=system.screen.snapshot(),
            planned_t=planned_epoch(system.cfg),
            hardware=system.hardware.summary(),
            audience_urls=audience_urls(),
            events=events.recent(after),
        )

    # ----- launch -----
    @app.post("/api/launch/<action>")
    def launch(action: str):
        ign = system.ignition
        body = request.get_json(silent=True) or {}
        try:
            if action == "arm":
                ign.arm()
            elif action == "disarm":
                ign.disarm()
            elif action == "start":
                if float(body.get("held_s", 0)) < ign.cfg["hold_to_start_s"] - 0.05:
                    return fail("Hold the LAUNCH button longer")
                ign.start_countdown()
            elif action == "abort":
                ign.abort("operator ABORT")
            elif action == "test":
                ign.test_relay(int(body.get("pad", -1)))
            elif action == "sync-pins":
                if not ign.sync_pins():
                    return fail("Could not send the pins: the system must be SAFE and the ESP32 connected")
            else:
                abort(404)
        except IgnitionError as exc:
            events.log("LAUNCH", f"Refused: {exc}", "WARN")
            return fail(str(exc))
        return ok(ignition=ign.snapshot())

    # ----- program layout (console + audience) -----
    @app.post("/api/layout")
    def layout():
        body = request.get_json(silent=True) or {}
        try:
            snap = system.layout.set(body.get("mode"), body.get("slots"))
        except ValueError as exc:
            return fail(str(exc), 400)
        return ok(layout=snap)

    # ----- audience screen: live cameras or video clips -----
    @app.post("/api/screen")
    def screen_set():
        body = request.get_json(silent=True) or {}
        try:
            snap = system.screen.set(body.get("source"), body.get("playlist"), body.get("order"), body.get("audio"))
        except ValueError as exc:
            return fail(str(exc), 400)
        if "source" in body:
            events.log("SCREEN", "Audience screen: " + ("LIVE cameras" if snap["source"] == "live" else "video clips"))
        return ok(screen=snap)

    @app.post("/api/media/upload")
    def media_upload():
        files = request.files.getlist("file")
        if not files:
            return fail("No video chosen", 400)
        added = []
        try:
            for f in files:
                added.append(system.screen.add(f.filename or "clip.mp4", f.save))
        except ValueError as exc:
            return fail(str(exc), 400)
        events.log("SCREEN", "Video added: " + ", ".join(added))
        return ok(added=added, screen=system.screen.snapshot())

    @app.post("/api/media/remove")
    def media_remove():
        name = str((request.get_json(silent=True) or {}).get("name") or "")
        system.screen.remove(name)
        return ok(screen=system.screen.snapshot())

    @app.get("/media/<path:name>")
    def media_file(name: str):
        p = system.screen.file_path(name)
        if not p:
            abort(404)
        return send_file(p, conditional=True, max_age=0)

    # ----- recording -----
    @app.post("/api/record/<action>")
    def record(action: str):
        if action == "start":
            system.recorder.start("manual")
        elif action == "stop":
            system.recorder.stop("manual")
        else:
            abort(404)
        return ok(recorder=system.recorder.snapshot())

    @app.post("/api/session/open")
    def open_session_folder():
        """Open the last test's folder in Windows Explorer."""
        last = system.recorder.last_session or {}
        folder = last.get("folder")
        if not folder or not os.path.isdir(folder):
            return jsonify(ok=False, error="No saved test folder yet"), 404
        if not hasattr(os, "startfile"):
            return jsonify(ok=False, error=f"Open this folder by hand: {folder}"), 409
        os.startfile(folder)  # noqa: S606 - local folder written by this app
        return ok(folder=folder)

    @app.post("/api/note")
    def note():
        text = ((request.get_json(silent=True) or {}).get("text") or "").strip()[:300]
        if text:
            events.log("OPERATOR", text)
        return ok()

    # ----- cameras -----
    @app.get("/camera/<cam_id>.mp4")
    def camera_mp4(cam_id: str):
        """Live camera video, unchanged, as fragmented MP4 for the browser (graphics card decode)."""
        cam = system.cameras.cameras.get(cam_id)
        if cam is None:
            abort(404)
        return Response(cam.stream_mp4(), mimetype="video/mp4",
                        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.get("/camera/<cam_id>.mjpg")
    def camera_stream(cam_id: str):
        """Fallback picture stream (JPEG) for a browser that cannot play the camera codec."""
        cam = system.cameras.cameras.get(cam_id)
        if cam is None:
            abort(404)

        def gen():
            for frame in cam.stream_mjpeg():
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(frame)).encode() + b"\r\n\r\n" + frame + b"\r\n")

        return Response(gen(), mimetype="multipart/x-mixed-replace; boundary=frame",
                        headers={"Cache-Control": "no-store"})

    # ----- system: version, updates, shutdown -----
    def _busy() -> str | None:
        if system.ignition.state != "SAFE":
            return "Launch control must be SAFE"
        if system.recorder.active:
            return "Stop the recording first"
        return None

    @app.get("/api/system")
    def system_info():
        return jsonify(ok=True, **updater.current())

    @app.post("/api/update/check")
    def update_check():
        try:
            info = updater.check()
        except Exception as exc:  # noqa: BLE001
            events.log("UPDATE", f"Update check failed: {exc}", "WARN")
            return fail(f"Update check failed: {exc}", 502)
        events.log("UPDATE", f"{info['behind']} new update(s) available" if info["update_available"]
                   else "Already up to date")
        return ok(**info)

    @app.post("/api/update/apply")
    def update_apply():
        reason = _busy()
        if reason:
            return fail(f"Cannot update now: {reason}")
        try:
            result = updater.apply()
        except Exception as exc:  # noqa: BLE001
            events.log("UPDATE", f"Update failed: {exc}", "WARN")
            return fail(f"Update failed: {exc}", 502)
        events.log("UPDATE", "Restarting with the new version…")
        updater.restart_later(on_exit=system.stop)
        return ok(restarting=True, **result)

    @app.post("/api/system/shutdown")
    def shutdown():
        reason = _busy()
        if reason:
            return fail(f"Cannot shut down now: {reason}")
        events.log("SYSTEM", "Shut down from the console")

        def _bye():
            time.sleep(0.5)
            try:
                system.stop()
            finally:
                os._exit(0)

        threading.Thread(target=_bye, daemon=True).start()
        return ok()

    from .settings_routes import register as register_settings
    register_settings(app, system)
    from .firmware_routes import register as register_firmware
    register_firmware(app, system)
    from .hardware_routes import register as register_hardware
    register_hardware(app, system)

    @app.get("/health")
    def health():
        return jsonify(ok=True, link=system.hub.snapshot()["link"], launch=system.ignition.state)

    return app
