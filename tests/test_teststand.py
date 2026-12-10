import json
import threading
import time
import zlib

import pytest

from teststand.config import DEFAULTS, load_config
from teststand.ignition.controller import ARMED, COUNTDOWN, LAUNCHING, SAFE, IgnitionController, IgnitionError
from teststand.ignition.drivers import Esp32Driver, SimulationDriver
from teststand.recorder.session import Recorder
from teststand.telemetry.protocol import ProtocolError, decode, encode
from teststand.telemetry.receiver import TelemetryHub
from teststand.telemetry.simulator import FakeNode


def wait_for(cond, timeout=5.0, step=0.02):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(step)
    return False


def ign_cfg(**kw):
    cfg = dict(DEFAULTS["ignition"], countdown_s=0.4, pulse_ms=200, arm_timeout_s=30, keepalive_ms=100)
    cfg.update(kw)
    return cfg


# ---------------- protocol ----------------
def test_protocol_roundtrip_and_crc():
    frame = encode({"type": "HELLO", "device_id": "PT-01", "boot_id": "x"})
    assert decode(frame)["type"] == "HELLO"
    bad = frame.replace(b"PT-01", b"PT-02")
    with pytest.raises(ProtocolError):
        decode(bad)


def test_command_frame_verifiable_like_esp32():
    """Re-implements the ESP32 check in ignition.ino: cut ',"crc32":"…"' and CRC the rest."""
    line = encode({"type": "IGN_FIRE", "device_id": "STAND", "target": "PT-01", "seq": 7, "pulse_ms": 1000})
    text = line.decode().rstrip("\n")
    idx = text.rfind(',"crc32":"')
    canonical = text[:idx] + "}"
    supplied = text[idx + 10:idx + 18]
    assert supplied == f"{zlib.crc32(canonical.encode()) & 0xFFFFFFFF:08x}"
    assert '"type":"IGN_FIRE"' in text and '"target":"PT-01"' in text and '"pulse_ms":1000' in text


def test_esp32_status_frame_format_is_accepted():
    # exactly what ignSendStatus() builds in the firmware
    canonical = ('{"boot_id":"abc-1","device_id":"PT-01","fire_count":2,'
                 '"protocol":"SMTCS-EDGE/1","state":"ARMED","type":"IGN_STATUS"}')
    crc = f"{zlib.crc32(canonical.encode()) & 0xFFFFFFFF:08x}"
    line = canonical[:-1] + f',"crc32":"{crc}"}}\n'
    msg = decode(line.encode())
    assert msg["state"] == "ARMED" and msg["fire_count"] == 2


# ---------------- launch state machine ----------------
PADS = [{"name": "R1", "pin": 15, "delay_s": 0}, {"name": "R2", "pin": 4, "delay_s": 0.5},
        {"name": "R3", "pin": -1, "delay_s": 1.0}, {"name": "R4", "pin": -1, "delay_s": 1.5}]


def ctl_for(driver=None, link=lambda: True, pads=PADS, **kw):
    return IgnitionController(ign_cfg(**kw), pads, driver or SimulationDriver(), link_ok=link)


class LiveSim(SimulationDriver):
    physical = True


def test_arm_blocked_without_esp32_link():
    ctl = ctl_for(LiveSim(), link=lambda: False)
    ctl.start()
    with pytest.raises(IgnitionError):
        ctl.arm()
    assert ctl.state == SAFE
    ctl.stop()


def test_one_button_fires_every_rocket_at_its_time():
    fired = []
    ctl = ctl_for(pulse_ms=200)
    ctl.on("fire", lambda pad, t: fired.append((pad, t)))
    ctl.start()
    with pytest.raises(IgnitionError):
        ctl.start_countdown()  # not armed
    ctl.arm()
    ctl.start_countdown()
    assert ctl.state == COUNTDOWN
    t0 = ctl.t_zero
    assert wait_for(lambda: ctl.state == LAUNCHING, 2)
    assert wait_for(lambda: ctl.state == SAFE, 4)          # sequence complete -> SAFE
    assert [p for p, _ in fired] == [0, 1, 2, 3]
    for (pad, t), want in zip(fired, (0, 0.5, 1.0, 1.5)):
        assert abs((t - t0) - want) < 0.1, (pad, t - t0)
    assert [p["status"] for p in ctl.snapshot()["pads"]] == ["LAUNCHED"] * 4
    ctl.stop()


def test_live_sequence_skips_rockets_without_pin_and_abort_stops_the_rest():
    fired = []
    ctl = ctl_for(LiveSim(), pulse_ms=200)
    ctl.on("fire", lambda pad, t: fired.append(pad))
    ctl.start()
    assert ctl.sequence() == [0, 1]                        # R3, R4 have no pin
    ctl.arm()
    ctl.start_countdown()
    assert wait_for(lambda: fired == [0], 2)
    ctl.abort()                                            # before R2 is due
    time.sleep(0.8)
    assert fired == [0] and ctl.state == SAFE
    snap = ctl.snapshot()
    assert [p["status"] for p in snap["pads"]] == ["LAUNCHED", "READY", "NO PIN", "NO PIN"]
    ctl.stop()


def test_cannot_arm_when_no_rocket_has_a_pin():
    ctl = ctl_for(LiveSim(), pads=[{"name": "R1", "pin": -1}])
    ctl.start()
    with pytest.raises(IgnitionError):
        ctl.arm()
    ctl.stop()


def test_abort_during_countdown_never_fires():
    fired = []
    ctl = ctl_for(countdown_s=0.5)
    ctl.on("fire", lambda *a: fired.append(a))
    ctl.start()
    ctl.arm()
    ctl.start_countdown()
    ctl.abort()
    time.sleep(0.8)
    assert ctl.state == SAFE and not fired
    ctl.stop()


def test_link_loss_aborts_countdown():
    link = {"ok": True}
    fired = []
    ctl = ctl_for(LiveSim(), link=lambda: link["ok"], countdown_s=1)
    ctl.on("fire", lambda *a: fired.append(a))
    ctl.start()
    ctl.arm()
    ctl.start_countdown()
    link["ok"] = False
    assert wait_for(lambda: ctl.state == SAFE, 1)
    assert "link" in ctl.last_abort_reason
    time.sleep(1.2)
    assert not fired
    ctl.stop()


def test_arm_timeout():
    ctl = ctl_for(arm_timeout_s=0.3)
    ctl.start()
    ctl.arm()
    assert wait_for(lambda: ctl.state == SAFE, 2)
    assert ctl.last_abort_reason == "arm timeout"
    ctl.stop()


# ---------------- end to end with the fake ESP32 ----------------
@pytest.fixture
def hub():
    cfg = dict(DEFAULTS["telemetry"], listen_host="127.0.0.1", listen_port=0)
    h = TelemetryHub(cfg)
    h.start()
    yield h
    h.stop()


def test_esp32_pins_and_sequence_on_the_right_channels(hub):
    node = FakeNode("127.0.0.1", hub.port)
    node.no_sensor = True                       # LCS: no pressure sensor fitted
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)             # status frames alone keep the link up
    assert hub.snapshot()["link"] == "LIVE" and hub.snapshot()["samples"] == 0

    pads = [{"name": "R1", "pin": 15, "delay_s": 0.8}, {"name": "R2", "pin": 4, "delay_s": 0},
            {"name": "R3", "pin": -1, "delay_s": 2}, {"name": "R4", "pin": -1, "delay_s": 3}]
    driver = Esp32Driver(hub, "PT-01")
    ctl = IgnitionController(ign_cfg(countdown_s=0.4, pulse_ms=200), pads, driver, link_ok=hub.link_ok)
    ctl.start()
    assert ctl.sync_pins()
    assert wait_for(lambda: node.fire_pins == [15, 4, -1, -1], 2)
    assert wait_for(lambda: ctl.snapshot()["pins_synced"], 3)
    ctl.arm()
    assert wait_for(lambda: driver.hardware_state()["state"] == "ARMED", 2)
    ctl.start_countdown()
    assert wait_for(lambda: node.fired_channels == [1, 0], 4)     # R2 at T+0, then R1 at T+0.8
    assert wait_for(lambda: ctl.state == SAFE and node.state == "SAFE", 3)
    ctl.stop()
    node.stop()


def test_esp32_deadman_when_keepalive_stops(hub):
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    driver = Esp32Driver(hub, "PT-01")
    driver.arm()  # one ARM, then silence (PC crashed)
    assert wait_for(lambda: node.state == "ARMED", 2)
    assert wait_for(lambda: node.state == "SAFE", 3)
    node.stop()


def test_fire_refused_by_node_when_not_armed(hub):
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    Esp32Driver(hub, "PT-01").fire(500)
    time.sleep(0.5)
    assert node.fire_count == 0
    node.stop()


# ---------------- recorder ----------------
class NoCams:
    def start_recording(self, d): pass
    def stop_recording(self): pass
    def snapshot(self): return []


def test_recorder_saves_launches_and_events(tmp_path):
    rec = Recorder(dict(DEFAULTS["recorder"], directory=str(tmp_path), auto_stop_after_fire_s=60), NoCams(),
                   lambda i: f"Rocket {i + 1}")
    rec.on_countdown(time.time() + 1)
    assert rec.active
    rec.on_fire(0, time.time())
    rec.on_fire(2, time.time())
    rec.on_safe("sequence complete")
    assert rec.snapshot()["auto_stop_pending"]
    summary = rec.stop("test")
    assert [x["rocket"] for x in summary["launches"]] == ["Rocket 1", "Rocket 3"]
    session = tmp_path / summary["session"]
    assert json.loads((session / "summary.json").read_text())["launches"][1]["pad"] == 3
    assert "Recording started" in (session / "events.log").read_text()


# ---------------- web ----------------
def test_web_api(tmp_path):
    from teststand.app import System
    from teststand.web.server import create_app
    cfg = load_config(None)
    cfg["telemetry"].update(listen_host="127.0.0.1", listen_port=0)
    cfg["recorder"]["directory"] = str(tmp_path)
    cfg["ignition"]["driver"] = "esp32"
    system = System(cfg)
    system.start()
    client = create_app(system).test_client()
    assert client.get("/").status_code == 200
    assert client.get("/live").status_code == 200
    s = client.get("/api/state").get_json()
    assert s["ignition"]["state"] == "SAFE" and s["telemetry"]["link"] == "OFFLINE"
    assert len(s["ignition"]["pads"]) == 4 and s["layout"]["mode"] in ("single", "split", "main3", "grid")
    r = client.post("/api/launch/arm")
    assert r.status_code == 409 and "ESP32" in r.get_json()["error"]
    assert client.post("/api/launch/abort").get_json()["ok"]
    assert client.post("/api/launch/start", json={"held_s": 0.1}).status_code == 409
    live = client.get("/api/live").get_json()
    assert live["title"] and len(live["pads"]) == 4 and "hardware" not in live
    system.stop()


def test_other_devices_get_the_audience_screen_only(tmp_path):
    system, _ = _system(tmp_path)
    from teststand.web.server import create_app
    client = create_app(system).test_client()
    remote = {"REMOTE_ADDR": "192.168.1.77"}
    assert client.get("/live", environ_base=remote).status_code == 200
    assert client.get("/api/live", environ_base=remote).status_code == 200
    assert client.get("/static/launch.css", environ_base=remote).status_code == 200
    assert client.get("/", environ_base=remote).status_code == 302          # sent to /live
    for path in ("/api/state", "/settings", "/api/settings", "/firmware"):
        assert client.get(path, environ_base=remote).status_code == 403, path
    for path in ("/api/launch/arm", "/api/launch/start", "/api/layout", "/api/record/start", "/api/settings"):
        assert client.post(path, json={}, environ_base=remote).status_code == 403, path
    assert system.ignition.state == "SAFE"


def test_planned_time_in_the_past_is_refused(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from teststand import updater
    from teststand.web.server import create_app
    monkeypatch.setattr(updater, "restart_later", lambda **kw: None)
    system, path = _system(tmp_path)
    client = create_app(system).test_client()
    pads = system.cfg["launch"]["pads"]
    past = (datetime.now() - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M")
    r = client.post("/api/settings", json={"launch": {"planned_at": past, "pads": pads}})
    assert r.status_code == 400 and "already passed" in r.get_json()["error"]
    future = (datetime.now() + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M")
    assert client.post("/api/settings", json={"launch": {"planned_at": future, "pads": pads}}).get_json()["ok"]
    system.stop()


def test_audience_screen_videos_then_live(tmp_path):
    import io
    system, _ = _system(tmp_path)
    from teststand.web.server import create_app
    client = create_app(system).test_client()
    remote = {"REMOTE_ADDR": "192.168.1.77"}
    up = lambda name, data=b"\x00" * 1000: client.post("/api/media/upload", data={"file": (io.BytesIO(data), name)},
                                                        content_type="multipart/form-data")
    assert up("intro.mp4").get_json()["added"] == ["intro.mp4"]
    assert up("intro.mp4").get_json()["added"] == ["intro (2).mp4"]
    assert up("notes.txt").status_code == 400
    assert up("../../evil.mp4").get_json()["added"] == ["evil.mp4"]
    assert not (tmp_path / "evil.mp4").exists()
    sc = client.post("/api/screen", json={"source": "clips", "playlist": ["intro.mp4", "evil.mp4"]}).get_json()["screen"]
    assert sc["source"] == "clips" and sc["playlist"] == ["intro.mp4", "evil.mp4"]
    sc = client.post("/api/screen", json={"order": ["evil.mp4", "intro (2).mp4", "intro.mp4"]}).get_json()["screen"]
    assert sc["playlist"] == ["evil.mp4", "intro.mp4"]
    live = client.get("/api/live", environ_base=remote).get_json()
    assert live["screen"]["source"] == "clips" and live["screen"]["playlist"] == ["evil.mp4", "intro.mp4"]
    r = client.get("/media/intro.mp4", environ_base=remote, headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.data) == 100
    assert client.get("/media/..%2Fconfig.yaml", environ_base=remote).status_code == 404
    for path in ("/api/screen", "/api/media/upload", "/api/media/remove"):
        assert client.post(path, json={}, environ_base=remote).status_code == 403, path
    client.post("/api/media/remove", json={"name": "evil.mp4"})
    from teststand.screen import Screen
    again = Screen(tmp_path)          # kept after a restart
    assert again.source == "clips" and again.snapshot()["playlist"] == ["intro.mp4"]
    assert client.post("/api/screen", json={"source": "live"}).get_json()["screen"]["source"] == "live"
    system.stop()


def test_layout_is_shared_and_kept(tmp_path):
    from teststand.layout import Layout
    ids = ["a", "b", "c"]
    lay = Layout(tmp_path / "layout.json", lambda: ids)
    assert lay.mode == "main3" and lay.slots == ["a", "b", "c"]
    lay.set("grid")
    assert lay.slots == ["a", "b", "c", None]
    lay.set(slots=["c", "a", None, None])
    again = Layout(tmp_path / "layout.json", lambda: ids)
    assert again.mode == "grid" and again.slots[:2] == ["c", "a"]
    with pytest.raises(ValueError):
        lay.set("nine")


def test_config_clamps_pulse_and_rejects_bad_driver(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("ignition: {pulse_ms: 99999, countdown_s: 0}\n")
    cfg = load_config(p)
    assert cfg["ignition"]["pulse_ms"] == 3000 and cfg["ignition"]["countdown_s"] == 3
    p.write_text("ignition: {driver: gpio}\n")
    with pytest.raises(ValueError):
        load_config(p)


def test_second_node_with_same_id_is_rejected(hub):
    a = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=a.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    time.sleep(0.3)
    b = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=b.run, daemon=True).start()
    time.sleep(1.5)
    snap = hub.snapshot()
    assert snap["link"] == "LIVE" and snap["gaps"] == 0
    a.stop(); b.stop()


# ---------------- updater ----------------
def _run(*cmd, cwd=None):
    import subprocess
    subprocess.run(cmd, cwd=cwd, check=True, capture_output=True)


def test_updater_detects_and_applies_update(tmp_path, monkeypatch):
    from teststand import updater
    bare, work, dev = tmp_path / "remote.git", tmp_path / "install", tmp_path / "dev"
    _run("git", "init", "-q", "--bare", "-b", "teststand/console", str(bare))
    _run("git", "clone", "-q", str(bare), str(dev))
    for repo in (dev,):
        _run("git", "config", "user.email", "t@t", cwd=repo); _run("git", "config", "user.name", "t", cwd=repo)
    (dev / "VERSION").write_text("1.0.0\n")
    _run("git", "checkout", "-q", "-b", "teststand/console", cwd=dev)
    _run("git", "add", "-A", cwd=dev); _run("git", "commit", "-qm", "v1", cwd=dev)
    _run("git", "push", "-q", "origin", "teststand/console", cwd=dev)
    _run("git", "clone", "-q", "-b", "teststand/console", str(bare), str(work))
    (work / "config.yaml").write_text("local settings\n")  # untracked, must survive
    monkeypatch.setattr(updater, "ROOT", work)
    monkeypatch.setattr(updater, "VERSION_FILE", work / "VERSION")

    assert updater.check()["update_available"] is False
    (dev / "VERSION").write_text("1.1.0\n")
    _run("git", "commit", "-qam", "New feature", cwd=dev)
    _run("git", "push", "-q", "origin", "teststand/console", cwd=dev)

    info = updater.check()
    assert info["update_available"] and info["behind"] == 1 and info["remote_version"] == "1.1.0"
    assert info["changes"][0]["title"] == "New feature"
    result = updater.apply()
    assert result["version"] == "1.1.0"
    assert (work / "config.yaml").read_text() == "local settings\n"
    assert updater.check()["update_available"] is False


def test_update_refused_while_armed(tmp_path):
    from teststand.app import System
    from teststand.web.server import create_app
    cfg = load_config(None)
    cfg["telemetry"].update(listen_host="127.0.0.1", listen_port=0)
    cfg["recorder"]["directory"] = str(tmp_path)
    system = System(cfg)
    system.ignition.state = "ARMED"
    client = create_app(system).test_client()
    r = client.post("/api/update/apply")
    assert r.status_code == 409 and "SAFE" in r.get_json()["error"]
    r = client.post("/api/system/shutdown")
    assert r.status_code == 409
    system.ignition.state = "SAFE"


def test_example_config_loads():
    from pathlib import Path
    cfg = load_config(Path(__file__).resolve().parent.parent / "config.example.yaml")
    assert cfg["ignition"]["driver"] == "simulation"
    assert all(c["url"] for c in cfg["cameras"])


# ---------------- v1.1: relay test, settings, system check, port in use ----------------
def test_relay_test_rules_simulation():
    ctl = ctl_for()
    ctl.start()
    assert ctl.test_relay(0) == 300
    ctl.arm()
    with pytest.raises(IgnitionError):
        ctl.test_relay(0)   # only from SAFE
    ctl.stop()


def test_relay_test_reaches_fake_esp32(hub):
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    driver = Esp32Driver(hub, "PT-01")
    ctl = IgnitionController(ign_cfg(), PADS, driver, link_ok=hub.link_ok)
    ctl.start()
    ctl.test_relay(0)
    assert wait_for(lambda: node.test_relays == ["fire"], 2)
    assert node.fire_count == 0
    assert wait_for(lambda: driver.hardware_state()["module"], 3)
    ctl.stop(); node.stop()


def test_port_in_use_is_reported_not_fatal():
    import socket as so
    blocker = so.socket(); blocker.bind(("127.0.0.1", 0)); blocker.listen()
    port = blocker.getsockname()[1]
    h = TelemetryHub(dict(DEFAULTS["telemetry"], listen_host="127.0.0.1", listen_port=port))
    h.start()
    assert h.snapshot()["port_error"] and h.snapshot()["link"] == "OFFLINE"
    blocker.close()
    assert wait_for(lambda: h.snapshot()["port_error"] is None, 8)
    h.stop()


def _system(tmp_path, extra=None):
    from teststand.app import System
    import yaml
    path = tmp_path / "config.yaml"
    data = {"telemetry": {"listen_host": "127.0.0.1", "listen_port": 0},
            "recorder": {"directory": str(tmp_path / "rec")}, **(extra or {})}
    path.write_text(yaml.safe_dump(data))
    cfg = load_config(path)
    return System(cfg, path), path


def test_settings_save_cameras_and_password_kept(tmp_path, monkeypatch):
    from teststand import updater
    from teststand.web.server import create_app
    import yaml
    system, path = _system(tmp_path)
    monkeypatch.setattr(updater, "restart_later", lambda **kw: None)
    client = create_app(system).test_client()
    body = {"ignition": {"countdown_s": "7", "driver": "esp32"},
            "launch": {"pads": [{"name": "Alpha", "pin": 15, "delay_s": 0}, {"name": "Bravo", "pin": "4", "delay_s": "2.5"},
                                {"name": "", "pin": -1, "delay_s": 5}, {"name": "Delta", "pin": -1, "delay_s": 8}]},
            "cameras": [{"id": "c1", "name": "STAND", "enabled": True, "ip": "192.168.1.60", "brand": "tapo",
                         "user": "admin", "password": "s3cret"}]}
    r = client.post("/api/settings", json=body)
    assert r.get_json()["ok"], r.get_json()
    saved = yaml.safe_load(path.read_text())
    assert saved["ignition"]["countdown_s"] == 7 and saved["cameras"][0]["password"] == "s3cret"
    assert saved["launch"]["pads"][1] == {"name": "Bravo", "pin": 4, "delay_s": 2.5}
    assert load_config(path)["launch"]["pads"][2]["name"] == "Rocket 3"
    r = client.post("/api/settings", json={"launch": {"pads": [{"name": "A", "pin": 15, "delay_s": 0},
                                                               {"name": "B", "pin": 4, "delay_s": 0.5}]}})
    assert r.status_code == 400                              # closer than pulse + 0.5 s
    r = client.post("/api/settings", json={"launch": {"pads": [{"name": "A", "pin": 12}]}})
    assert r.status_code == 400                              # GPIO 12 is not an allowed fire pin
    r = client.post("/api/settings", json={"launch": {"pads": [{"name": "A", "pin": 4}, {"name": "B", "pin": 4}]}})
    assert r.status_code == 400                              # same pin twice
    cfg = load_config(path)
    assert cfg["cameras"][0]["record_url"] == "rtsp://admin:s3cret@192.168.1.60:554/stream1"
    assert cfg["cameras"][0]["preview_url"].endswith("/stream2")
    # page never receives the password, and saving it back unchanged keeps it
    got = client.get("/api/settings").get_json()["settings"]["cameras"][0]
    assert got["password"] == "********"
    r = client.post("/api/settings", json={"cameras": [got]})
    assert r.get_json()["ok"]
    assert yaml.safe_load(path.read_text())["cameras"][0]["password"] == "s3cret"
    # invalid settings are refused and not written
    r = client.post("/api/settings", json={"ignition": {"driver": "gpio"}})
    assert r.status_code == 400
    assert yaml.safe_load(path.read_text())["ignition"]["driver"] == "esp32"


def test_settings_refused_while_armed(tmp_path):
    from teststand.web.server import create_app
    system, _ = _system(tmp_path)
    system.ignition.state = "ARMED"
    r = create_app(system).test_client().post("/api/settings", json={})
    assert r.status_code == 409
    system.ignition.state = "SAFE"


def test_system_check_runs(tmp_path):
    from teststand.web.server import create_app
    system, _ = _system(tmp_path, {"telemetry": {"listen_host": "127.0.0.1", "listen_port": 0, "esp_ip": "127.0.0.1"}})
    system.hub.start()
    j = create_app(system).test_client().get("/api/check").get_json()
    ids = {c["id"]: c for c in j["checks"]}
    assert {"network", "port", "firewall", "esp_ping", "esp_link", "ignition", "disk"} <= set(ids)
    assert "adc" not in ids
    assert ids["esp_link"]["status"] == "FAIL" and ids["esp_link"]["fix"]
    assert j["summary"] == "FAIL"
    system.hub.stop()


def test_camera_test_with_local_video(tmp_path):
    import subprocess
    from teststand.cameras.camera import ffmpeg_path
    from teststand.web.server import create_app
    if not ffmpeg_path():
        pytest.skip("no ffmpeg")
    clip = tmp_path / "c.mp4"
    subprocess.run([ffmpeg_path(), "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=5",
                    "-t", "1", str(clip)], check=True)
    system, _ = _system(tmp_path)
    client = create_app(system).test_client()
    j = client.post("/api/cameras/test", json={"url": str(clip)}).get_json()
    assert j["ok"] and j["image"].startswith("data:image/jpeg;base64,")
    j = client.post("/api/cameras/test", json={"url": str(tmp_path / "missing.mp4")}).get_json()
    assert not j["ok"]


# ---------------- Hikvision ISAPI camera settings ----------------
def test_hikvision_read_and_apply():
    import base64
    import http.server
    from teststand.cameras import hikvision
    NS = 'xmlns="http://www.hikvision.com/ver20/XMLSchema"'
    state = {"w": "2560", "h": "1440", "fps": "2000", "dt": "true", "name": "true", "t1": "false", "t1txt": "OLD"}
    puts = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def _auth(self):
            if self.headers.get("Authorization") != "Basic " + base64.b64encode(b"admin:pw").decode():
                self.send_response(401); self.send_header("WWW-Authenticate", 'Basic realm="cam"'); self.end_headers()
                return False
            return True

        def _send(self, xml):
            self.send_response(200); self.send_header("Content-Type", "application/xml"); self.end_headers()
            self.wfile.write(xml.encode())

        def do_GET(self):
            if not self._auth(): return
            p = self.path
            if p == "/ISAPI/System/deviceInfo":
                self._send(f'<DeviceInfo {NS}><model>DS-TEST</model><firmwareVersion>V5</firmwareVersion></DeviceInfo>')
            elif p.endswith("/capabilities"):
                self._send(f'<StreamingChannel {NS}><Video><videoResolutionWidth opt="3200,2560,1920">x</videoResolutionWidth>'
                           f'<videoResolutionHeight opt="1800,1440,1080">x</videoResolutionHeight>'
                           f'<maxFrameRate opt="2000,1500,1000,50">x</maxFrameRate></Video></StreamingChannel>')
            elif p.startswith("/ISAPI/Streaming/channels/"):
                self._send(f'<StreamingChannel {NS}><id>{p[-3:]}</id><Video><videoCodecType>H.264</videoCodecType>'
                           f'<videoResolutionWidth>{state["w"]}</videoResolutionWidth><videoResolutionHeight>{state["h"]}'
                           f'</videoResolutionHeight><maxFrameRate>{state["fps"]}</maxFrameRate></Video></StreamingChannel>')
            elif p.endswith("/overlays"):
                self._send(f'<VideoOverlay {NS}><TextOverlayList><TextOverlay><id>1</id><enabled>{state["t1"]}</enabled>'
                           f'<displayText>{state["t1txt"]}</displayText></TextOverlay></TextOverlayList>'
                           f'<DateTimeOverlay><enabled>{state["dt"]}</enabled></DateTimeOverlay>'
                           f'<channelNameOverlay><enabled>{state["name"]}</enabled></channelNameOverlay></VideoOverlay>')

        def do_PUT(self):
            if not self._auth(): return
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            puts.append((self.path, body))
            assert "ns0:" not in body
            import re
            if "Streaming" in self.path:
                state["w"] = re.search(r"<videoResolutionWidth>(\d+)<", body).group(1)
                state["fps"] = re.search(r"<maxFrameRate>(\d+)<", body).group(1)
            else:
                state["dt"] = re.search(r"<DateTimeOverlay><enabled>(\w+)<", body).group(1)
                state["t1txt"] = re.search(r"<displayText>([^<]*)<", body).group(1)
            self._send(f'<ResponseStatus {NS}><statusCode>1</statusCode></ResponseStatus>')

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ip = f"127.0.0.1:{srv.server_address[1]}"
    with pytest.raises(hikvision.CameraError):
        hikvision.read(ip, "admin", "wrong")
    info = hikvision.read(ip, "admin", "pw")
    main = info["streams"]["main"]
    assert info["model"] == "DS-TEST" and main["resolution"] == "2560x1440" and main["fps"] == 20
    assert main["resolutions"] == ["3200x1800", "2560x1440", "1920x1080"] and main["fps_options"][0] == 20
    assert info["osd"] == {"date_time": True, "camera_name": True, "texts": [{"id": "1", "enabled": False, "text": "OLD"}]}
    done = hikvision.apply(ip, "admin", "pw", {"streams": {"main": {"resolution": "3200x1800", "fps": "15"}},
                                                "osd": {"date_time": False, "texts": [{"id": "1", "enabled": True, "text": "SK"}]}})
    assert len(done) == 2 and state["w"] == "3200" and state["fps"] == "1500"
    assert state["dt"] == "false" and state["t1txt"] == "SK"
    srv.shutdown()


# ---------------- firmware over Ethernet ----------------
def test_ota_upload_to_fake_esp32(hub):
    import hashlib
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    sessions = hub.snapshot()["sessions"]
    image = bytes([0xE9]) + bytes(range(256)) * 1200
    progress = []
    hub.ota_upload(image, hashlib.md5(image).hexdigest(), progress.append)
    assert node.ota_images == [image] and progress[-1] == len(image)
    assert wait_for(lambda: hub.link_ok() and hub.snapshot()["sessions"] > sessions, 8)
    with pytest.raises(RuntimeError):
        hub.ota_upload(image, "0" * 32)   # wrong MD5 -> ESP32 refuses
    node.stop()


def test_firmware_manager_upload_and_source(hub, tmp_path):
    from teststand.firmware import FirmwareManager
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    fm = FirmwareManager({}, tmp_path, hub)
    assert "OTA_BEGIN" in fm.read()          # seeded from firmware/esp32_pressure_ota
    fm.write("void setup(){}\nvoid loop(){}\n")
    assert fm.read().startswith("void setup")
    with pytest.raises(RuntimeError):
        fm.start_upload()                    # nothing compiled yet
    fm.start_upload(b"not a firmware")
    assert wait_for(lambda: fm.job["state"] == "FAILED", 3)
    image = bytes([0xE9]) + b"\x00" * 50000
    fm.start_upload(image)
    assert wait_for(lambda: fm.job["state"] in ("DONE", "FAILED"), 20)
    assert fm.job["state"] == "DONE", fm.job["log"]
    assert node.ota_images[-1] == image
    node.stop()


def test_hardware_scan_flags_device_with_no_code(hub):
    from teststand.hardware import HardwareMonitor
    hw = HardwareMonitor(hub)
    node = FakeNode("127.0.0.1", hub.port)
    node.extra_i2c = [0x76]          # a BME280 plugged in, not in the code
    node.pin_states = {14: "low"}    # something wired to GPIO 14
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(lambda: hw.report is not None, 5)   # scanned automatically on connect
    rows = {r["where"]: r for r in hw.items()}
    assert rows["I2C 0x48"]["status"] == "IN USE"
    assert rows["I2C 0x76"]["status"] == "NO CODE" and "BME280" in rows["I2C 0x76"]["what"]
    assert rows["GPIO 14"]["status"] == "NO CODE"
    assert rows["GPIO 2"]["status"] == "FREE"
    assert hw.summary() == {"report": True, "no_code": 2, "missing": 0}
    node.extra_i2c = []                # unplug -> re-scan shows it gone
    first = hw.received
    assert hw.request() and wait_for(lambda: hw.received != first, 5)
    assert hw.summary()["no_code"] == 1
    node.stop()


def test_hardware_report_from_real_firmware_format():
    from teststand.telemetry.protocol import decode
    # exact line produced by firmware/esp32_pressure_ota (host-compiled) — CRC must verify
    from pathlib import Path
    line = (Path(__file__).parent / "hw_report_esp32.txt").read_bytes()
    msg = decode(line)
    assert msg["type"] == "HW_REPORT" and msg["i2c_used"] == [72]


def test_other_commands_do_not_corrupt_firmware_upload(hub):
    import hashlib
    node = FakeNode("127.0.0.1", hub.port)
    threading.Thread(target=node.run, daemon=True).start()
    assert wait_for(hub.link_ok, 5)
    stop = threading.Event()

    def spam():   # e.g. the Hardware page re-scanning while an upload runs
        while not stop.is_set():
            hub.send({"type": "HW_SCAN", "device_id": "STAND"})
            time.sleep(0.001)
    threading.Thread(target=spam, daemon=True).start()
    image = bytes([0xE9]) + bytes(range(256)) * 4000
    try:
        hub.ota_upload(image, hashlib.md5(image).hexdigest())
    finally:
        stop.set()
    assert node.ota_images[-1] == image
    node.stop()


def test_camera_passthrough_fmp4(tmp_path):
    """Camera video is passed through unchanged as fragmented MP4 (browser decodes it)."""
    import shutil
    import subprocess
    from teststand.cameras import fmp4
    from teststand.cameras.camera import Camera
    exe = shutil.which("ffmpeg")
    if not exe:
        import pytest
        pytest.skip("ffmpeg not installed")
    src = tmp_path / "in.mp4"
    subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=30", "-t", "3",
                    "-c:v", "libx264", "-g", "30", "-pix_fmt", "yuv420p", str(src)], check=True)
    cam = Camera({"id": "c", "name": "C", "url": str(src)})
    cam.start()
    try:
        assert wait_for(lambda: cam.status == "LIVE" and cam.mime, 10)
        assert cam.mime.startswith('video/mp4; codecs="avc1.')
        gen = cam.stream_mp4()
        init = next(gen)
        assert init[4:8] == b"ftyp" and b"moov" in init
        first = next(gen)
        assert first[4:8] == b"moof"
        assert fmp4.fragment_info(first[:int.from_bytes(first[:4], "big")])[0]   # starts at a key frame
        assert wait_for(lambda: cam.fps > 20, 8)
    finally:
        cam.stop()


def test_planned_launch_time(tmp_path):
    from datetime import datetime, timedelta
    from teststand.config import planned_epoch
    from teststand.web.server import create_app
    when = (datetime.now() + timedelta(hours=2)).replace(microsecond=0)
    system, _ = _system(tmp_path, {"launch": {"planned_at": when.isoformat(timespec="minutes")}})
    live = create_app(system).test_client().get("/api/live").get_json()
    assert abs(live["planned_t"] - when.replace(second=0).timestamp()) < 1
    assert planned_epoch({"launch": {"planned_at": ""}}) is None
    with pytest.raises(ValueError):
        load_config_text = tmp_path / "bad.yaml"
        load_config_text.write_text("launch: {planned_at: tomorrow morning}\n")
        load_config(load_config_text)
