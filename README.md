# LCS STELLAR — Stellar Kinetics Launch Control

<img src="assets/logo-256.png" width="96" alt="LCS STELLAR">

The launch console for real launches: **cameras, launch controls for up to 4 rockets, video recording, and an audience screen** any device on the network can open. No pressure, no thrust — the ESP32 runs without a sensor and only drives the fire relays.

Branch `launch/console`. It is built from SFT STELLAR (`teststand/console`, the static-fire console) and installs next to it in its own folder.

## What it does

| Part | Folder | Job |
|---|---|---|
| Launch | `teststand/ignition/` | One LAUNCH button: SAFE → ARMED → COUNTDOWN → LAUNCHING (each rocket fires at its own T+ time, set in Settings) → SAFE. ABORT stops the rockets not yet fired. |
| ESP32 link | `teststand/telemetry/` | The ESP32 connects over Ethernet (TCP 9100). Its status frames every 0.5 s keep the link alive. |
| Cameras | `teststand/cameras/` | Live picture passed to the browser unchanged (full resolution and frame rate, decoded on the graphics card) + recording at full quality. |
| Program layout | `teststand/layout.py` | Which cameras are on screen and how the screen is split (1, 2, 1+2, 2×2, 1+3). The console and every audience screen show the same layout. |
| Recorder | `teststand/recorder/` | One folder per session: camera videos, event log, which rockets launched and when. |
| Web | `teststand/web/` | Console (this PC only) and the audience screen `/live` (any device). |
| Firmware | `firmware/esp32_pressure_ota/` | 4 fire channels. The pin of each rocket is set in Settings and sent to the ESP32. |

## Safety rules

* Only this PC can control anything. Other devices get the audience screen (`/live`) and nothing else (HTTP 403).
* ARM needs a checklist and the ESP32 connected (live relays). LAUNCH must be held for 1.5 s.
* Rockets fire one relay pulse at a time, at least pulse + 0.5 s apart. ABORT (button, Esc or Space) stops everything.
* The ESP32 goes SAFE by itself if the PC stops sending keep-alives (1.5 s), if the link drops, or if the console window closes (3 s).
* A rocket without a fire pin cannot be launched. Fire pins are limited to GPIO 2, 4, 13, 14, 15, 16, 17 and cannot be shared.

## Install on Windows

1. Run `install/Install LCS STELLAR.bat`.
2. It installs to `%USERPROFILE%\LCS STELLAR` and creates the **LCS STELLAR** icon.
3. Double-click the icon. Console: `http://localhost:5060`. Audience screen: `http://<this PC's IP>:5060/live`.

SFT STELLAR and LCS STELLAR both talk to the ESP32 on port 9100, so run one of them at a time.

## Developer

```bash
pip install -r requirements.txt
cp config.example.yaml config.yaml
python -m teststand.app --config config.yaml
python -m pytest -q tests
```
