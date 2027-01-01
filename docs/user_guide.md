# AeroGuard — Operator & Experimenter User Guide (`NFR-U-04`, `RAI-01`)

> **Important Safety Notice (`RAI-01`):** AeroGuard is a supplementary screening prototype for controlled bench experiments and classroom demonstration. It is **NOT** a certified life-safety gas or smoke alarm, does not measure calibrated gas concentrations (`ppm`), and performs no autonomous emergency actions. Never rely on it as a substitute for certified detectors.

---

## 1. Quick-Start (Hardware-Free Demo Mode)

1. **Create `.env` in the repository root** (if not done yet):
   ```powershell
   Copy-Item config\.env.example .env
   ```
   Edit `.env` to set `AEROGUARD_DEVICE_KEY` and `AEROGUARD_DASHBOARD_PASSWORD`.

2. **Terminal 1 — Start the FastAPI Backend:**
   ```powershell
   .\.venv\Scripts\python.exe -m aeroguard.backend.app
   ```

3. **Terminal 2 — Start the Vue.js (Vite) Dashboard:**
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://127.0.0.1:5173` in your browser and sign in with your `.env` credentials (`operator`). Vite automatically proxies `/api` requests to the local FastAPI backend (`http://127.0.0.1:8000`).

4. **Terminal 3 — Stream Live Telemetry (Mock or Physical ESP32):**
   - **Without hardware (`--mock`):**
     ```powershell
     .\.venv\Scripts\python.exe -m aeroguard.backend.serial_bridge --mock --scenario clean_air --skip-warmup
     ```
     Try other scenarios: `steam`, `ethanol`, `gas`, `smoke`, `dht_fail`, `g_pinned`, `reboot`, `disconnect`.
   - **With physical ESP32 over USB Serial:**
     ```powershell
     .\.venv\Scripts\python.exe -m aeroguard.backend.serial_bridge --port COM3
     ```
   - **Or use the 1x Sample Replay panel (`DS-06`):** Inside the Vue.js dashboard, locate **Event History & 1x Sample Replay**, pick `smoke_replay_sample.csv` or `multi_event_demo.csv`, and click **Start 1x** (`source='replay'`).

---

## 2. System Statuses & Local RGB LED / Buzzer Mapping (`FR-LI-01`, `OI-12`)

| Status | Meaning | Dashboard Colour & Icon | RGB LED (`GPIO 25/26/27`) | Active Buzzer (`GPIO 14`) |
| --- | --- | --- | --- | --- |
| **`NORMAL`** | Readings near clean-air baseline | Green `✅` | Solid Green | Off |
| **`MONITORING`** | Probable harmless interference (e.g. steam) | Amber `👁️` | Solid Amber (R+G) | Off |
| **`REVIEW_REQUIRED`** | Mixed or unusual evidence; inspect area | Orange `⚠️` | Slow-blink Amber (`1 Hz`) | Off |
| **`ALERT`** | Evidence of gas/smoke or `>60%` FS override | Red `🚨` | Fast-blink Red (`4 Hz`) | **Pulsing Beep** *(silent only while muted)* |
| **`WARMING_UP`** | MQ-2 heater stabilizing after boot/reboot | Blue `🔥` | Slow-blink Blue (`0.5 Hz`) | Off |
| **`FAULT`** | Sensor pinned (`0`/`4095`), DHT stale `>10 s`, or internal error | Purple `🔧` | Double-blink Magenta (R+B) | Off |
| **`UNAVAILABLE`** | No valid telemetry `>5 s` / 10 s node watchdog | Grey `🔌` | Double-blink Magenta (R+B) | Off |

---

## 3. Operator Actions During an Alert Episode (`FR-HR-01` to `FR-HR-08`)

- **Confirm Alert:** Logs in the append-only `audit_log` that a person has acknowledged the episode.
- **Mute Buzzer (5 min):** Silences **only the buzzer** for the current alert episode (`300 s` auto-expiring). Status banners, the flashing red LED, and event logging remain completely active. A new alert episode after expiry sounds the buzzer again.
- **Mark Suspected False Alarm:** Records an operator annotation (max `280` characters) for post-session review. Annotations **never** alter thresholds, fuzzy rules, or ML models automatically.

---

## 4. Known Limitations (`RAI-04`, `RAI-09`)

- Uses a single low-cost MQ-2 sensor whose raw ADC reading (`G`) drifts with heater temperature, humidity, and aging — never calibrated `ppm`.
- Before physical lab sessions are collected, the bundled `v0_synthetic` model is trained on synthetic proxy sessions and must be re-trained on real `data/raw/` recordings before final evaluation.
- If the backend stops, the dashboard displays **Backend Unavailable** immediately rather than stale data.
