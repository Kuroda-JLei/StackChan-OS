# StackChan-OS

Clean-room AI Desktop Pet Robot OS for M5Stack StackChan (ESP32-S3 + local PC backend + iPhone web 3D control).

This repo is a fresh rebuild. It deliberately does **not** reuse the business logic of the
old `StackChan/StackChan2` project. It only reuses the **hardware-verified pin map** and the
**ESP-IDF v5.5.4** toolchain, and (for P1) will extract the Three.js model from the old
`mobile_app/robot_3d.js`.

## Layout

```
firmware/            ESP-IDF C++17 firmware (target: esp32s3, 16MB flash / 8MB PSRAM)
  main/              board bring-up, display, servo, control engine, transports
  components/ftservo Feetech SCS serial-bus servo driver (MIT, vendored)
  components/py32    M5 PY32 IO expander driver (MIT, vendored)
backend/             FastAPI WebSocket <-> device bridge (USB serial or Wi-Fi TCP)
tests/               device protocol contract + virtual hardware simulator + pytest (P0)
web/                 (P1) apple-style minimal web UI with 3D joystick
```

## P0 capabilities (done)

- ILI9342C 320x240 status UI: battery + charge state (AXP2101), online/offline, client, IP, pose.
- Servo bring-up: PY32 enables the VM rail, both servos center on boot.
- Position-mode soft limits: yaw -128..+128°, pitch 3..87°, with a 5° execution margin
  (executable yaw -123..123°, pitch 8..82°). Out-of-range frames are rejected whole.
- 50 Hz execution cap with latest-value overwrite (queue depth 1, no backlog).
- 3.5 s heartbeat timeout -> safe state (holds current pose, never recenters).
- Single controller mutex (extra clients are observers -> `E_NOT_CONTROLLER`).
- Dual control channels: USB Serial/JTAG line-JSON **and** Wi-Fi soft-AP + TCP:8765.
- Timestamped readback (`rx_t`) for end-to-end latency measurement.
- Stall protection on pitch (and yaw): current/load-based, shrinks runtime travel and holds.

Wire protocol: see `tests/PROTOCOL.md`.

## P2 capabilities (sensors / avatar)

- Si12T top 3-zone head touch (0x68): Press/Release/SwipeForward/SwipeBackward -> emotion + event.
- BMI270 IMU (0x69): shake detection -> dizzy emotion + event.
- PY32 12-LED ring (0x6F): 5 Morandi presets, auto-linked to emotion.
- Servo idle breathing micro-motion, emotion auto-fallback, natural blink.
- Power save: idle 60 s dim, 120 s release torque + LEDs off; touch/shake/command wake.
- Low battery (<15%) restricts servo travel and breathing, emits `battery_low` once.
- Deep-night mode (default 23:00-07:00, `STACKCHAN_NIGHT_START`/`STACKCHAN_NIGHT_END`):
  the backend pushes `config{night,mute}` to devices advertising the `night` capability.

## Build firmware (ESP-IDF v5.5.4)

```powershell
# from a PowerShell where the IDF environment is exported
& "<IDF_PATH>\export.ps1"
cd firmware
idf.py build
```

The verified pins live in `firmware/main/board_pins.h`.

## Run the backend

```powershell
cd backend
python -m pip install -r requirements.txt
$env:STACKCHAN_LINK = "serial:COM3"     # or  tcp:192.168.4.1:8765
$env:STACKCHAN_PORT = "8765"
python app.py
```

Browser clients connect to `ws://<pc>:8765/ws`. The first client is the controller, the rest
are observers. `GET /healthz` and `GET /state` report link/controller/last-state.
