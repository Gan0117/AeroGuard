# AeroGuard

**An Explainable Multi-Sensor System for Gas and Smoke Event Screening**  
Course: SCSE3103 Cognitive Computing (Semester I 2026/2027) · Group DNF (Gan Rui En, Lee Ming Da, Tan Choon Da)

> **Safety Notice (`RAI-01`):** AeroGuard is a supplementary screening prototype for controlled bench experiments and classroom demonstration. It is **not** a certified gas or smoke alarm and must never be relied upon as a life-safety device. **No open flame or ignition** is permitted in any test or demonstration.

---

## 1. Environment Setup (Python 3.11)

Use **Python 3.11** for full wheel compatibility with `scikit-learn`, `scikit-fuzzy`, `scipy`, and `fastapi`, plus **Node.js 18+** for the Vue.js (Vite) dashboard in `frontend/`.

### First-Time Setup (Windows PowerShell)

```powershell
# 1. Create virtual environment with Python 3.11
py -3.11 -m venv .venv

# 2. Install pinned dependencies
.\.venv\Scripts\pip.exe install -r requirements.txt

# 3. Install local package in editable mode
.\.venv\Scripts\pip.exe install --no-deps -e .
```

### Daily Activation & Verification

```powershell
# Activate virtual environment
.\.venv\Scripts\Activate.ps1

# Run unit tests
pytest -v

# Start Vue.js (Vite) dashboard (separate terminal; requires Node.js 18+)
cd frontend
npm install
npm run dev
# Open http://127.0.0.1:5173 (proxies /api -> http://127.0.0.1:8000)
```

### Secrets & Local Configuration

Copy `config/.env.example` to `.env` in the repository root and fill in local values when running the backend/dashboard. **Never commit `.env` or database files (`*.db`) to Git** (`NFR-S-03`).

---

## 2. Hardware Setup & ESP32 Firmware

### Pin Mapping (`firmware/aeroguard_node/src/main.cpp`)

| Component | ESP32 Pin | Notes |
| --- | :---: | --- |
| MQ-2 Analogue Out (`AO`) | `GPIO 34` | **Must pass through a voltage divider (`10 kΩ` series, `15 kΩ` to GND)** |
| DHT22 `DATA` | `GPIO 4` | Use `10 kΩ` pull-up if using a bare DHT22 sensor |
| RGB LED — Red Anode (via `220 Ω`) | `GPIO 25` | Single common-cathode RGB LED; optional during initial data collection |
| RGB LED — Green Anode (via `220 Ω`) | `GPIO 26` | Single common-cathode RGB LED; optional during initial data collection |
| RGB LED — Blue Anode (via `220 Ω`) | `GPIO 27` | Single common-cathode RGB LED; optional during initial data collection |
| Active Buzzer (`ALERT` only, when not muted) | `GPIO 14` | Optional during initial data collection |

### Pre-Connection Safety Check (`FR-SN-01`)

1. Wire the MQ-2 `AO` pin through the `10 kΩ / 15 kΩ` voltage divider.
2. **Measure the divider output voltage with a multimeter before connecting `GPIO 34`** to verify it does not exceed **3.3 V**. Save a photo/log of this measurement.

### Flashing the Firmware (VS Code + PlatformIO)

1. Install the **PlatformIO IDE** extension from the VS Code Extensions Marketplace (wait for first-time initialization to finish, then restart VS Code).
2. If your PC does not detect a COM port when plugging in the ESP32, install the matching USB-to-Serial driver (usually **CP2102** or **CH340**).
3. In VS Code, open the `firmware/aeroguard_node` folder (PlatformIO will automatically read `platformio.ini` and download the ESP32 toolchain + `DHT sensor library` + `Adafruit Unified Sensor`).
4. Click **Upload (`→`)** on the bottom PlatformIO toolbar to build and flash the ESP32.
5. **Important:** Close VS Code's Serial Monitor before running `record.py`, otherwise the COM port will remain locked.
6. Firmware behavior:
   - Samples MQ-2 at **1 Hz** and DHT22 at **0.5 Hz**, emitting newline-delimited JSON at **115200 baud** (`Section 5.1`).
   - If a DHT22 read fails, sends `t_c: null, h_rh: null, dht_ok: false` and never resends stale values (`FR-SN-06`).

---

## 3. Data Collection Method

Based on `docs/requirement.md` (`FR-DC-01`–`08`, `FR-ML-04`):

### Dataset Targets

- **Total sequences:** `150–160` labelled trials, balanced across 4 classes (~38–40 per class).
- **Session spread:** At least **8 sessions** across at least **4 separate days** (varying time of day / ventilation / ambient humidity).
  - Recommended schedule: **4 days × 2 sessions/day = 8 sessions**, **20 trials/session** (5 per class) = **160 trials**.
- **Held-out split (`FR-ML-04`):** After collection finishes, lock **2 complete sessions** as the final held-out test set before any model tuning or fuzzy membership re-fitting.

### Classes & Safe Proxy Stimuli

| Label | Sub-Label | Safe Proxy Stimulus | Safety Rules |
| --- | --- | --- | --- |
| `normal` | *(empty)* | Clean ambient air | Baseline condition, no stimulus |
| `interference` | `steam` | Warm/hot water vapour (~20 trials) | Keep safe distance; **never wet the sensor** |
| `interference` | `ethanol` | Brief 70% ethanol mist (~20 trials) | Spray at fixed distance; **never spray directly onto sensor** |
| `gas` | *(empty)* | Unignited butane release | Small fixed release; **strictly no ignition / no flame** |
| `smoke` | *(empty)* | Incense smoke proxy | Well-ventilated approved area; **no open flame**. Fall back to 3 classes if facility disallows (`OI-07`). |

### Recommended 3-Person Team Workflow

- **Person A (Stimulus & Ventilation):** Releases stimuli at consistent distance/duration and ventilates between trials.
- **Person B (Recorder CLI):** Runs `record.py`, enters session metadata, starts/ends trials, and presses `o` at stimulus onset.
- **Person C (Monitor & Log):** Watches live `g_raw` recovery to baseline and records session anomalies in `docs/dataset_log.md`.

### Immutability Rule (`FR-DC-08`)

- Raw CSV files saved in `data/raw/` must **never be edited manually**.
- Any labelling mistakes must be recorded in a separate correction file under `data/labels/` and logged in `docs/dataset_log.md`.

---

## 4. Data Collection Step-by-Step

### Step 0: Practice with Mock Data (No Hardware Needed)

Verify the workflow on your laptop before plugging in the ESP32:

```powershell
.\.venv\Scripts\python.exe -m aeroguard.ml.record --mock --warmup-seconds 5 --session-id TEST_MOCK_01
```

### Step 1: Run 1 Pilot Session (30–45 minutes)

Before full collection, run one pilot session to determine:
1. **MQ-2 warm-up time (`OI-02`):** Observe how long `g_raw` takes to stabilize in clean air after power-on.
2. **Saturation check:** Run 2–3 trials per class and verify `g_raw` does not pin at `4095` (increase distance or reduce release if it saturates).
3. **Separability & safety (`OI-06`, `OI-07`):** Check ethanol vs. butane response curves and confirm safe smoke collection.

### Step 2: Run Formal Collection Sessions

1. **Find the ESP32 COM port:**
   ```powershell
   .\.venv\Scripts\python.exe -m aeroguard.ml.record --list-ports
   ```
2. **Start a recording session** (replace `COM3` and `S20261214_01` as appropriate):
   ```powershell
   .\.venv\Scripts\python.exe -m aeroguard.ml.record --port COM3 --session-id S20261214_01 --warmup-seconds 180
   ```
3. **Enter session metadata** when prompted (`location`, `ventilation`, `notes`).
4. **Wait for warm-up** to finish (the CLI automatically sets the initial clean-air baseline). You can also run `b` after 1–2 minutes of clean air to refresh the baseline.
5. **Run trials in mixed/alternating order** (avoid 5 identical gas trials back-to-back):
   - Start trial: type `n`, `st`, `et`, `g`, or `sm` (blocked automatically if not recovered to baseline; use `--force` only if necessary).
   - Release stimulus and immediately press `o` to mark `stimulus_onset = True`.
   - Record the full response window (e.g. 20–30 s).
   - End trial: type `e` to enter `recovery`.
6. **Clean-Air Recovery (`FR-DC-04`):** Ventilate after every trial and use `s` to confirm `Recovery: OK` before starting the next trial.
7. **Finish & Log:** Type `q` to close the CSV cleanly. Copy the printed summary row into `docs/dataset_log.md`.

### `record.py` Interactive Commands

| Command | Action |
| --- | --- |
| `s` / `status` | Show latest `G`, `T`, `H`, `dht_ok`, baseline, recovery status, and trial counts |
| `b` / `baseline` | Update clean-air baseline from recent 10 readings (only outside active trials) |
| `n` (or `start normal`) | Start a `normal` trial |
| `st` (or `start steam`) | Start an `interference` (`steam`) trial |
| `et` (or `start ethanol`) | Start an `interference` (`ethanol`) trial |
| `g` (or `start gas`) | Start a `gas` trial |
| `sm` (or `start smoke`) | Start a `smoke` trial |
| `o` / `onset` | Mark `stimulus_onset = True` on the next recorded sample |
| `e` / `end` | End active trial and enter `recovery` |
| `h` / `help` | Show command help |
| `q` / `quit` | Stop recording, save metadata JSON, and print `dataset_log.md` row |

---

## 5. Repository Structure

```text
AeroGuard/
├── firmware/aeroguard_node/   # ESP32 C++ firmware (VS Code + PlatformIO)
├── config/                    # YAML configs & .env.example (never commit real .env)
├── src/aeroguard/
│   ├── schemas.py             # Shared Pydantic contracts (Section 5)
│   ├── backend/               # Module 1: FastAPI, health monitor, SQLite, replay, serial_bridge
│   ├── ml/                    # Module 2: record.py, features, synthetic.py, ML classifier, baselines, eval
│   └── reasoning/             # Module 3: Mamdani fuzzy engine, decision rules, explanations
├── frontend/                  # Module 3: Vue.js (Vite) dashboard (http://127.0.0.1:5173)
├── data/
│   ├── raw/                   # Immutable raw session CSVs & metadata JSONs
│   ├── labels/                # Separate label-correction files (FR-DC-08)
│   └── samples/               # Sample CSVs for hardware-free replay demo
├── models/                    # Versioned trained models & model cards
├── tests/                     # pytest unit, fault (FT-01..FT-17), and regression tests
├── docs/                      # requirement.md, implementation_plan.md, dataset_log.md
├── pyproject.toml             # Package & pytest configuration
└── requirements.txt           # Pinned Python 3.11 dependencies
```
