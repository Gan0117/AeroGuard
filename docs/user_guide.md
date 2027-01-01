# AeroGuard — Operator & Experimenter User Guide (`NFR-U-04`, `FR-LI-04`, `RAI-01`, `RAI-04`)

> **Permanent Safety & Scope Notice (`RAI-01`, `FR-UI-08`):** AeroGuard is a supplementary screening prototype for controlled bench experiments and classroom demonstration. It is **NOT** a certified life-safety gas or smoke alarm, does **not** display calibrated gas concentrations (`ppm`), does **not** output a probability of danger, and performs **no** autonomous emergency actions (such as closing gas valves or calling emergency services). **The human operator remains solely accountable** for investigating alerts and following site safety procedures.

---

## 1. Intended vs. Excluded Use (`RAI-01`)

| Intended Use | Strictly Excluded Use |
| --- | --- |
| Controlled bench experiments and SCSE3103 classroom demonstrations using approved non-ignition proxy stimuli | Replacing, bypassing, or certifying against any life-safety gas or smoke alarm standard |
| Studying whether hybrid ML + Mamdani fuzzy + rule reasoning reduces nuisance alerts vs. fixed thresholds | Autonomous emergency actuation, unattended residential/industrial monitoring, or calibrated `ppm` measurement |

---

## 2. Quick-Start (Hardware-Free Demo or Live ESP32)

1. **Create `.env` in the repository root** (never commit `.env` to Git, `NFR-S-03`):
   ```powershell
   Copy-Item config\.env.example .env
   ```
   Set `AEROGUARD_DEVICE_KEY`, `AEROGUARD_DASHBOARD_USER` (default `operator`), and `AEROGUARD_DASHBOARD_PASSWORD`.

2. **Terminal 1 — Start the Local FastAPI Backend (`127.0.0.1:8000`):**
   ```powershell
   .\.venv\Scripts\python.exe -m aeroguard.backend.app
   ```

3. **Terminal 2 — Start the Vue.js (Vite) Dashboard (`127.0.0.1:5173`):**
   ```powershell
   cd frontend
   npm install
   npm run dev
   ```
   Open `http://127.0.0.1:5173` in your browser and sign in via the login gate (`FR-UI-10`, `FT-17`). Vite proxies `/api` requests locally to `http://127.0.0.1:8000`.

4. **Terminal 3 — Stream Telemetry or Run 1x Sample Replay:**
   - **Mock live stream (no hardware):**
     ```powershell
     .\.venv\Scripts\python.exe -m aeroguard.backend.serial_bridge --mock --scenario clean_air --skip-warmup
     ```
     Supported scenarios: `clean_air`, `steam`, `ethanol`, `gas`, `smoke`, `dht_fail`, `g_pinned`, `reboot`, `disconnect`.
   - **Physical ESP32 over USB Serial (`115200` baud):**
     ```powershell
     .\.venv\Scripts\python.exe -m aeroguard.backend.serial_bridge --port COM3
     ```
   - **1x Sample Replay (`FR-UI-09`, `DS-06`):** Inside the Vue.js dashboard, locate **Event History & 1x Sample Replay**, select `smoke_replay_sample.csv`, `multi_event_demo.csv`, or `TEST_MOCK_01.csv`, and click **▶ Start 1x**. The top bar immediately displays the purple **`● REPLAY MODE`** badge so replayed data is never confused with live sensor readings (`FR-RP-04`). Click **■ Stop** to end replay.

---

## 3. Reading the Vue.js Dashboard (`FR-UI-01`–`12`, `NFR-U-01`–`02`)

Every operational screen refreshes at **1 Hz** (`FR-UI-12`) and displays:

1. **Permanent Non-Alarm Banner (`FR-UI-08`):** Yellow notice pinned at the top of Login, Operational, and Backend Unavailable screens.
2. **Mode Badge (`FR-UI-09`):** **`● LIVE MODE`** (green) or **`● REPLAY MODE`** (purple) in the header bar alongside your role and Logout button.
3. **Prominent 7-State Status Banner (`FR-UI-01`, `NFR-U-01`):** Pairs colour, icon, and text label (readable without colour vision), active configuration, episode ID, `Safety Override (>60% FS)` tag when triggered, and the active **`🔇 BUZZER MUTED — MM:SS left`** countdown pill (`FR-UI-06`).
4. **5-Minute Sensor Trends (`FR-UI-02`):** Live SVG charts of **MQ-2 Gas Response (`G`, raw ADC 0–4095)**, **Temperature (`T`, °C)**, and **Relative Humidity (`H`, %RH)**. Missing DHT22 reads render as visible line gaps rather than interpolated values.
5. **Cognitive Evidence & Plain-Language Explanation (`FR-UI-03`, `FR-EX-01`–`07`):**
   - **Plain-Language Explanation:** Deterministic, 100% log-backed sentence stating measurement directions, cautious classifier prediction (*"possible"*), fired fuzzy rule IDs/descriptions, override notice (if triggered), and recommended human action.
   - **Model Scores (`not probability of danger`):** Per-class classifier scores (`FR-ML-06`).
   - **APS (`0–100`) & Fired Fuzzy Rules:** Relative Alert Priority Score (`low < 35`, `moderate 35–<65`, `high ≥ 65`) and active rules `R1`–`R6` with firing strengths (`FR-FZ-06`).
6. **Device Health & Provenance (`FR-UI-04`):** Health state and cause, seconds since last telemetry, warm-up countdown, latest raw `G`/`T`/`H`, accepted/rejected/duplicate/out-of-order counts, active model version, and read-only config SHA-256 prefix.
7. **Event History & 1x Sample Replay (`FR-UI-07`):** Recent status transitions with UTC timestamp, episode ID, status, source (`live`/`replay`), APS, predicted class, and explanation.

---

## 4. System Statuses & Local RGB LED / Buzzer Mapping (`FR-LI-01`–`04`, `OI-12`)

The ESP32 node (`firmware/aeroguard_node/src/main.cpp`) drives one common-cathode RGB LED (`GPIO 25` Red, `GPIO 26` Green, `GPIO 27` Blue via `220 Ω` resistors) and one active buzzer (`GPIO 14`):

| System Status | Meaning & Operator Action | Dashboard Colour & Icon | RGB LED Pattern (`GPIO 25/26/27`) | Active Buzzer (`GPIO 14`) |
| --- | --- | --- | --- | --- |
| **`NORMAL`** | Readings near clean-air baseline; no action needed | Green `✅ NORMAL` | Solid Green | Off |
| **`MONITORING`** | Probable harmless interference (e.g. steam); system keeps watching | Amber `👁️ MONITORING` | Solid Amber (R+G) | Off |
| **`REVIEW_REQUIRED`** | Mixed, unusual, incomplete-window, or unmatched-rule evidence; inspect area | Orange `⚠️ REVIEW REQUIRED` | Slow-blink Amber (`1 Hz`) | Off |
| **`ALERT`** | Evidence of gas/smoke or `>60%` FS override; investigate immediately & ventilate if safe | Red `🚨 ALERT` | Fast-blink Red (`4 Hz`, **unchanged while muted**) | **Pulsing Beep (`2 Hz`)** *(silent only while muted)* |
| **`WARMING_UP`** | MQ-2 heater stabilizing after boot or node reboot; wait before relying on readings | Blue `🔥 WARMING UP` | Slow-blink Blue (`0.5 Hz`) | Off |
| **`FAULT`** | `G` pinned at `0`/`4095` (5×), DHT22 null/stale `>10 s`, or internal reasoning/model error; check wiring & backend | Purple `🔧 FAULT` | Double-blink Magenta (R+B) | Off |
| **`UNAVAILABLE`** | No valid telemetry `>5 s` (backend) or `>10 s` no-backend watchdog (ESP32); check USB cable & bridge | Slate `🔌 UNAVAILABLE` | Double-blink Magenta (R+B) | Off |

---

## 5. Operator Actions During an Alert Episode (`FR-UI-05`, `FR-HR-01`–`08`)

Controls under **Human Review Actions** are active whenever an alert episode (`episode_id`) is open and record every action to the **append-only SQLite `audit_log`** by **operator role only** (`DR-04`, zero personal data):

- **✓ Confirm Alert (`FR-HR-01`):** Records that an operator acknowledged the episode.
- **🔇 Mute Buzzer (5 min) (`FR-HR-02`–`04`, `FR-LI-03`):** Silences **only the ESP32 buzzer** for `300 s` on the **current episode**. Status banners, the 4 Hz red LED, dashboard visibility, and event logging remain fully active. The mute expires automatically; a new episode after expiry sounds the buzzer again (`FT-11`, `FT-12`).
- **⚑ Mark False Alarm (`FR-HR-05`, `NFR-S-06`):** Saves a suspected-false-alarm flag with an optional note (max `280` characters, escaped on display). Annotations are stored for manual post-session review only — they **never** alter thresholds, fuzzy rules, or ML models automatically (`FR-HR-07`), and no UI control can disable detection (`FR-HR-08`).

---

## 6. Fail-Safe "Backend Unavailable" State (`FR-UI-11`, `FT-10`)

If the FastAPI backend stops, crashes, or becomes unreachable (`2.5 s` request timeout or HTTP 5xx), the Vue.js dashboard **immediately hides the last known status** and displays a high-contrast **`🔌 Backend Unavailable`** screen with a **Retry Now** button. Stale `NORMAL` statuses are never shown while disconnected. On HTTP 401 (expired session), the dashboard immediately returns to the login gate (`FT-17`).

---

## 7. Known Limitations (`RAI-04`, `RAI-09`)

- **Raw ADC Response Only:** `G` (`0–4095`) and gas deviation (`%` of full scale) reflect raw MQ-2 voltage across the `10 kΩ / 15 kΩ` divider, never calibrated `ppm`.
- **Single-Sensor Cross-Sensitivity & Drift:** A single SnO₂ MQ-2 responds broadly to combustible gas, smoke, ethanol mist, humidity, and heater aging; ethanol vs. butane confusion remains a known residual risk.
- **Relative Priority & Model Scores:** `APS` (`0–100`) is a relative decision priority and classifier outputs are **model scores**, never calibrated probabilities of danger (`NFR-R-05`).
- **Synthetic PoC Baseline:** Until physical multi-session `data/raw/` recordings complete in Sprint 2/3, `v0_synthetic` is a synthetic placeholder model for end-to-end software demonstration only.
