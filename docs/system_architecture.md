# AeroGuard — Complete System Architecture

| Field | Details |
| --- | --- |
| **Project** | AeroGuard: An Explainable Multi-Sensor System for Gas and Smoke Event Screening |
| **Course** | SCSE3103 Cognitive Computing (Semester I 2026/2027) |
| **Team (Group DNF)** | Tan Choon Da · Lee Ming Da · Gan Rui En |
| **Version** | 1.0 (Phase 2 Design Architecture) |
| **Date** | 14 December 2026 |
| **Basis** | `docs/requirement.md` (v0.2), `docs/implementation_plan.md`, `Simulation/fuzzy_rule_simulation.py` |

> **Scope Disclaimer (RAI-01):** AeroGuard is a supplementary screening prototype for controlled bench experiments and classroom demonstration. It is **not** a certified life-safety gas/smoke alarm, does not measure calibrated gas concentrations (ppm), and performs no autonomous emergency actuation.

---

## 1. High-Level System Architecture

AeroGuard uses a **5-component, layered neuro-symbolic (hybrid cognitive) architecture** running entirely on local hardware (ESP32 sensor node + single laptop CPU, zero external/cloud runtime dependencies per `NFR-E-01` and `NFR-P-04`).

### 1.1 End-to-End Architecture Diagram

```mermaid
flowchart TB
    subgraph HW["CMP-1: Edge Sensor Node (ESP32 · VS Code + PlatformIO)"]
        MQ2["MQ-2 Gas Sensor<br/>(5V Heater, AO 0-5V)"]
        VDIV["Voltage Divider<br/>(10kΩ / 15kΩ → ≤3.0V)"]
        DHT["DHT22 Sensor<br/>(T °C, H %RH @ 0.5 Hz)"]
        ESP["ESP32 MCU<br/>ADC1 12-bit @ 1 Hz<br/>Watchdog 10s"]
        LED["Single RGB LED (Common Cathode)<br/>(5 Indicator Groups)"]
        BUZ["Active Buzzer<br/>(ALERT & Unmuted Only)"]

        MQ2 --> VDIV --> ESP
        DHT --> ESP
        ESP --> LED
        ESP --> BUZ
    end

    subgraph BE["CMP-2: Backend Service (Python · FastAPI · 127.0.0.1 / LAN)"]
        AUTH["Auth Layer<br/>(X-Device-Key & Session Auth)"]
        ING["Ingestion & Pydantic Validator<br/>(Seq/Reboot Check, UTC Stamp)"]
        HLTH["Device-Health Monitor<br/>(UNAVAILABLE / FAULT / WARMING_UP)"]
        PIPE["Fail-Safe Pipeline Runner<br/>(Exception → FAULT)"]
        API["REST API<br/>(/telemetry, /status, /readings,<br/>/events, /health, /episodes/*)"]
    end

    subgraph COG["CMP-3: Cognitive Reasoning Pipeline (scikit-learn · scikit-fuzzy)"]
        FEAT["Shared Feature Extractor<br/>(10s Window / 1s Hop,<br/>Clean-Air Ref in NORMAL only)"]
        ML["ML Classifier<br/>(RF / LR / SVM Pipeline<br/>→ Class + Model Scores)"]
        FZZ["Mamdani Fuzzy Engine<br/>(R1–R6, Centroid → APS 0-100<br/>+ Rule Firing Strengths)"]
        DEC["Decision & Episode Engine<br/>(Health → Override >60% FS → 3x3 Fusion<br/>Episode & 5-min Mute Timer)"]
        EXP["Faithful Explanation Generator<br/>(Deterministic Templates<br/>Backed 100% by Logged Values)"]
    end

    subgraph STORE["Local Persistence & Versioned Config"]
        SQLITE[("SQLite (WAL Mode)<br/>telemetry · episodes<br/>event_log · audit_log (append-only)")]
        CFG["Versioned YAML Configs<br/>(system.yaml · fuzzy.yaml<br/>fusion.yaml + SHA-256 Hash)"]
        MDL["Versioned ML Artefacts<br/>(model_vX.joblib + model_card.json)"]
    end

    subgraph UI["CMP-4: Dashboard (Vue.js)"]
        LOGIN["Login Gate"]
        LIVE["Live Status Banner + 5-min G/T/H Charts<br/>Explanation & Device Health Panel<br/>Permanent Disclaimer & Replay Badge"]
        HITL["Human Oversight Controls<br/>(Confirm · Mute 5m · Mark False Alarm)"]
        RPL_UI["Replay Control Panel<br/>(Launch 1x Sample Replay e.g. DS-06)"]
        HIST["Event & Audit History View"]
    end

    subgraph TOOLS["CMP-5: Offline Data, Replay & Evaluation Tools (CLI · pytest)"]
        REC["record.py<br/>(Session/Trial Labelling CLI)"]
        CSV[("Immutable Raw CSVs<br/>data/raw/ & data/samples/")]
        RPL["replay.py<br/>(1x Real-Time / Max Speed)"]
        EVAL["train.py & evaluate.py<br/>(GroupKFold, 3-Way + Ablation,<br/>FT-01..FT-17 & C6 Verifier)"]
    end

    ESP -- "JSON Telemetry (1 Hz)<br/>serial_bridge.py (USB Serial 115200 / --mock)" --> AUTH
    AUTH --> ING
    ING --> SQLITE
    ING --> HLTH
    HLTH --> PIPE
    PIPE --> FEAT
    FEAT --> ML
    FEAT --> FZZ
    ML --> DEC
    FZZ --> DEC
    HLTH -. "Strict Precedence" .-> DEC
    DEC --> EXP
    EXP --> SQLITE
    DEC --> API
    API -- "Status + Mute Flag" --> ESP

    CFG -. "Read-Only at Runtime" .-> PIPE
    MDL -. "Loaded at Boot" .-> ML

    LOGIN --> LIVE
    LIVE <--> |"≥1 Hz Poll (HTTP)"| API
    HITL -- "POST /episodes/{id}/{action}" --> API
    RPL_UI -- "POST /replay/{start|stop}" --> API
    HIST <-- "GET /events" --> API

    ING -. "Active Session" .-> REC
    REC --> CSV
    CSV --> RPL
    RPL -- "Same Validation & Pipeline<br/>(source='replay')" --> ING
    CSV --> EVAL
    EVAL --> MDL
```

### 1.2 Component Responsibilities & Technology Stack

| ID | Component | Tech Stack | Core Responsibilities |
| --- | --- | --- | --- |
| **CMP-1** | Sensor Node Firmware | ESP32 C++ (VS Code + PlatformIO) | Sample MQ-2 (1 Hz) & DHT22 (0.5 Hz); emit JSON telemetry with monotonic `seq` and `uptime_ms`; drive LED & buzzer from backend status; enforce 10 s connection-loss watchdog. |
| **CMP-2** | Backend Service | Python, FastAPI, Pydantic, SQLite (WAL) | Authenticate node & dashboard; run `serial_bridge.py` (USB Serial bridge + `--mock` simulator); validate payloads; detect duplicates/reboots; run Device-Health state machine; wrap reasoning in fail-safe handler; persist telemetry/events/audit; expose REST API. |
| **CMP-3** | Reasoning Pipeline | `scikit-learn`, `scikit-fuzzy`, NumPy | Compute sliding-window temporal features (`features.py`); classify 4 classes (`classifier.py`); run Mamdani fuzzy inference (`fuzzy.py`); apply precedence, override & 3×3 fusion (`decision.py`); generate faithful plain-language explanations (`explain.py`). |
| **CMP-4** | Operator Dashboard | Vue.js (Vite) | Authenticated UI; ≥1 Hz refresh; non-alarm disclaimer; color+icon+text status banner; 5-min G/T/H trends; model scores, APS & explanation; device health; Confirm/Mute/False-Alarm controls; 1x sample Replay control panel (`record.py` stays CLI); "Backend Unavailable" fallback. |
| **CMP-5** | Data & Evaluation Tools | Python CLI, `pytest` | Session/trial recording with recovery gate (`record.py`); 1x/max-speed CSV replay (`replay.py`); reproducible `GroupKFold` training (`train.py`); 3-way + fuzzy-ablation evaluation (`evaluate.py`); automated `FT-01`–`FT-17`, `S1`–`S5`, and `C6` tests. |

### 1.3 Deployment & Transport Topology

- **Host Machine:** Single laptop CPU running `uvicorn` (FastAPI backend on `127.0.0.1:8000` or LAN IP) and Vue.js frontend (Vite dev server on `127.0.0.1:5173` or static build served locally).
- **Node-to-Backend Transport (`OI-01`, Decided):**
  - **USB Serial only:** The ESP32 is powered over USB and emits 1 Hz newline-delimited JSON at 115200 baud over USB Serial, receiving `STATUS:<STATE>:<MUTED>\n` replies back over USB Serial. `src/aeroguard/backend/serial_bridge.py` forwards each telemetry message to `POST /api/v1/telemetry` (with `X-Device-Key`) and relays the returned status/mute flag back to the ESP32. It also includes a `--mock` mode (`clean_air`, `steam`, `ethanol`, `gas`, `smoke`, `dht_fail`, `g_pinned`, `reboot`) for hardware-free live testing.

---

## 2. Hardware Architecture & Circuit Diagram (`CMP-1`)

### 2.1 Bill of Materials (Core Budget ≈ RM40)

| Component | Specification | Qty | Purpose |
| --- | --- | :---: | --- |
| **ESP32 DevKit v1** | Dual-core MCU, 3.3 V logic, 12-bit ADC1 | 1 | Sensor acquisition, USB serial telemetry, LED & buzzer control |
| **MQ-2 Gas Sensor Module** | SnO₂ heater (5 V, ~150 mA), analog `AO` (0–5 V) | 1 | Broad-spectrum combustible gas / smoke / ethanol response (`G`) |
| **DHT22 (AM2302)** | Digital single-wire T/H sensor (3.3–5 V, 0.5 Hz max) | 1 | Ambient temperature (`T`, °C) and relative humidity (`H`, %RH) |
| **Voltage Divider Resistors** | $R_1 = 10\,\text{k}\Omega$ (1%), $R_2 = 15\,\text{k}\Omega$ (1%) | 1 each | Scales MQ-2 0–5 V `AO` safely down to 0–3.0 V for ESP32 ADC |
| **RGB LED (Common Cathode)** | 5 mm RGB LED + three $220\,\Omega$ resistors | 1 + 3 | Visual status indication across 5 indicator groups (`FR-LI-01`) |
| **Active Buzzer (3.3 V / 5 V)** | Piezo buzzer (+ NPN S8050/2N2222 + $1\,\text{k}\Omega$ base resistor if > 20 mA) | 1 | Audible alert **only** in `ALERT` state when unmuted (`FR-LI-02`) |
| **Pull-Up Resistor** | $10\,\text{k}\Omega$ (omit if using breakout PCB with built-in pull-up) | 1 | DHT22 single-wire data line pull-up to 3.3 V |

### 2.2 ADC Voltage Divider Safety Design (`FR-SN-01`)

The MQ-2 heating element requires **5 V**, so its analog output `AO` can swing up to **5.0 V**. Because ESP32 GPIO/ADC pins are strictly **3.3 V tolerant**, a resistive voltage divider is mandatory:

$$V_{\text{ADC}} = V_{\text{AO}} \times \frac{R_2}{R_1 + R_2} = 5.0\,\text{V} \times \frac{15\,\text{k}\Omega}{10\,\text{k}\Omega + 15\,\text{k}\Omega} = 3.0\,\text{V} \le 3.3\,\text{V}$$

- **Safety Margin:** 0.3 V headroom below the 3.3 V rail; remains within the linear region of ESP32 `ADC_11db` attenuation (usable range ~0.15–3.1 V).
- **Pre-Connection Check:** Measure $V_{\text{ADC}}$ with a multimeter at full MQ-2 output before connecting the wire to `GPIO34`. Record photo/measurement log per `FR-SN-01`.
- **ADC Channel Selection:** Must use **ADC1** (`GPIO32`–`GPIO39`), **never ADC2**, because ADC2 is disabled whenever ESP32 Wi-Fi is active.

### 2.3 Complete Circuit Schematic (ASCII Wiring Diagram)

```text
                          USB 5V (from Laptop)
                                   │
                    ┌──────────────┴──────────────┐
                    ▼                             ▼
             +--------------+              +--------------+
             |  MQ-2 Module |              | ESP32 DevKit |
             |              |              |              |
             |  VCC (5V) ◄──┼──── 5V ──────┤ VIN (5V)     |
             |  GND      ───┼──── GND ─────┤ GND          |
             |  AO (0-5V)   |              |              |
             +------+-------+              |              |
                    │                      |              |
                [R1 = 10kΩ]                |              |
                    │                      |              |
                    ├──────────────────────┤ GPIO34 (ADC1_CH6, Input Only)
                    │                      |              |
                [R2 = 15kΩ]                |              |
                    │                      |              |
                   GND                     |              |
                                           |              |
             +--------------+              |              |
             | DHT22 Sensor |              |              |
             |              |              |              |
             |  VCC (3.3V)◄─┼──── 3.3V ────┤ 3V3          |
             |              |      │       |              |
             |              |  [10kΩ]*     |              |
             |              |      │       |              |
             |  DATA     ───┼──────┴───────┤ GPIO4 (Digital I/O)
             |  GND      ───┼──── GND ─────┤ GND          |
             +--------------+              |              |
                                           |              |
                                           |   Status RGB LED (Common Cathode)
                                           | GPIO25 ──[220Ω]──► Red Anode   ─┐
                                           | GPIO26 ──[220Ω]──► Green Anode ─┼─► Common Cathode ──► GND
                                           | GPIO27 ──[220Ω]──► Blue Anode  ─┘
                                           |              |
                                           |   Active Buzzer Driver (Low-Side NPN)
                                           |              |       5V ──► Buzzer (+)
                                           |              |              Buzzer (-) ──► Collector (Q1: S8050/2N2222)
                                           | GPIO14 ──[1kΩ]───────────────────────────► Base (Q1)
                                           |              |              GND ◄───────── Emitter (Q1)
                                           +--------------+

   * Note: 10kΩ pull-up resistor on DHT22 DATA is omitted if using a 3-pin breakout module with an onboard pull-up.
   * All GND pins (MQ-2, R2 bottom, DHT22, RGB LED cathode, Q1 emitter, ESP32 GND) share a common ground rail.
```

### 2.4 ESP32 Pinout Summary

| ESP32 Pin | Direction | Connected Peripheral | Notes |
| --- | --- | --- | --- |
| `VIN` (5V) | Power | MQ-2 `VCC`, Buzzer `+` | Powered via laptop USB 5 V rail |
| `3V3` | Power | DHT22 `VCC` (+ 10 kΩ pull-up) | Clean 3.3 V logic supply |
| `GND` | Power | Common Ground | Shared across all sensors, divider, LED, transistor |
| `GPIO34` | Analog In | MQ-2 `AO` via 10 kΩ / 15 kΩ divider | `ADC1_CH6` (input-only, Wi-Fi safe, 12-bit 0–4095) |
| `GPIO4` | Digital I/O | DHT22 `DATA` | Polled non-blockingly at 0.5 Hz (every 2000 ms) |
| `GPIO25` | Digital Out | RGB LED — Red (via 220 Ω) | PWM or digital high/low |
| `GPIO26` | Digital Out | RGB LED — Green (via 220 Ω) | PWM or digital high/low |
| `GPIO27` | Digital Out | RGB LED — Blue (via 220 Ω) | PWM or digital high/low |
| `GPIO14` | Digital Out | Buzzer transistor base (via 1 kΩ) | Active **only** when `status == ALERT` and `muted == false` |

### 2.5 Firmware Non-Blocking Scheduler & Local Indication Mapping

- **1 Hz Task (`1000 ms`):** Read `analogRead(34)` (optional brief oversampling average of 8 reads to reduce ADC jitter, clamped `0–4095`), increment `seq`, attach `uptime_ms = millis()`, include latest DHT22 values (`null` + `dht_ok=false` if last 0.5 Hz read failed — never resend stale values per `FR-SN-06`), emit JSON telemetry.
- **0.5 Hz Task (`2000 ms`):** Read DHT22; update buffer and `dht_ok` flag.
- **Watchdog Task (`10000 ms`):** If no valid status reply is received from backend for 10 s (`FR-SN-08`), override local indicators to **Connection Lost** (never show `NORMAL`), and keep attempting auto-reconnect (`FR-SN-10`).

| Indicator Group (`FR-LI-01`) | System Statuses | LED Colour & Pattern (Decided `OI-12`) | Buzzer Behaviour (`FR-LI-02`, `FR-LI-03`) |
| --- | --- | --- | --- |
| **1. Normal** | `NORMAL` | Solid Green | Off |
| **2. Monitoring / Review** | `MONITORING`, `REVIEW_REQUIRED` | Solid Amber (R+G) for `MONITORING`; Slow-blink Amber (1 Hz) for `REVIEW_REQUIRED` | Off |
| **3. Alert** | `ALERT` | Fast-blink Red (4 Hz) (unchanged when muted) | Pulsing Beep (On when unmuted; **Silent** when muted) |
| **4. Warming Up** | `WARMING_UP` | Breathing / Slow-blink Blue (0.5 Hz) | Off |
| **5. Fault / Connection Lost** | `FAULT`, `UNAVAILABLE`, Node Watchdog (>10 s) | Double-blink Magenta (R+B) / Solid Red-Blue alternating | Off |

---

## 3. Data Model & Storage Architecture

### 3.1 Entity-Relationship Diagram (SQLite WAL Database)

```mermaid
erDiagram
    SESSIONS ||--o{ TELEMETRY : "contains"
    EPISODES ||--o{ EVENT_LOG : "tracks_transitions"
    EPISODES ||--o{ AUDIT_LOG : "reviewed_by"

    SESSIONS {
        text session_id PK
        text started_at_utc
        text ended_at_utc
        text location
        text ventilation
        int warmup_seconds
        text notes
    }

    TELEMETRY {
        int id PK
        text received_at_utc
        text device_id
        text fw_version
        text session_id FK
        int seq
        int uptime_ms
        int g_raw
        real t_c
        real h_rh
        int dht_ok
        text source
    }

    EPISODES {
        text episode_id PK
        text started_at_utc
        text ended_at_utc
        text source
        text configuration
        int is_active
        text confirmed_at_utc
        text muted_until_utc
        int marked_false_alarm
        text false_alarm_note
    }

    EVENT_LOG {
        text event_id PK
        text episode_id FK
        text time_utc
        text source
        text configuration
        text previous_status
        text new_status
        text predicted_class
        text class_scores_json
        real aps
        text aps_band
        text fired_rules_json
        text feature_values_json
        text fusion_cell
        int override_applied
        text health_cause
        text explanation_text
        text model_version
        text rule_config_version
    }

    AUDIT_LOG {
        text audit_id PK
        text time_utc
        text action
        text episode_id FK
        text operator_role
        text note
    }
```

### 3.2 SQLite Relational Schema (`storage.py`, WAL Mode)

SQLite runs with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;` to support concurrent writes from the ingestion pipeline and 1 Hz reads from the Vue.js dashboard without locking.

```sql
CREATE TABLE IF NOT EXISTS sessions (
    session_id      TEXT PRIMARY KEY,
    started_at_utc  TEXT NOT NULL,
    ended_at_utc    TEXT,
    location        TEXT NOT NULL,
    ventilation     TEXT NOT NULL,
    warmup_seconds  INTEGER NOT NULL,
    notes           TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS telemetry (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at_utc TEXT NOT NULL,
    device_id       TEXT NOT NULL,
    fw_version      TEXT NOT NULL,
    session_id      TEXT REFERENCES sessions(session_id),
    seq             INTEGER NOT NULL,
    uptime_ms       INTEGER NOT NULL,
    g_raw           INTEGER NOT NULL CHECK (g_raw BETWEEN 0 AND 4095),
    t_c             REAL CHECK (t_c IS NULL OR (t_c BETWEEN -40.0 AND 80.0)),
    h_rh            REAL CHECK (h_rh IS NULL OR (h_rh BETWEEN 0.0 AND 100.0)),
    dht_ok          INTEGER NOT NULL CHECK (dht_ok IN (0, 1)),
    source          TEXT NOT NULL CHECK (source IN ('live', 'replay'))
);
CREATE INDEX IF NOT EXISTS idx_telemetry_time ON telemetry(received_at_utc);
CREATE INDEX IF NOT EXISTS idx_telemetry_session ON telemetry(session_id, received_at_utc);

CREATE TABLE IF NOT EXISTS episodes (
    episode_id         TEXT PRIMARY KEY,
    started_at_utc     TEXT NOT NULL,
    ended_at_utc       TEXT,
    source             TEXT NOT NULL CHECK (source IN ('live', 'replay')),
    configuration      TEXT NOT NULL CHECK (configuration IN ('fixed_threshold', 'ml_only', 'hybrid', 'fuzzy_only')),
    is_active          INTEGER NOT NULL CHECK (is_active IN (0, 1)),
    confirmed_at_utc   TEXT,
    muted_until_utc    TEXT,
    marked_false_alarm INTEGER NOT NULL DEFAULT 0 CHECK (marked_false_alarm IN (0, 1)),
    false_alarm_note   TEXT
);

CREATE TABLE IF NOT EXISTS event_log (
    event_id            TEXT PRIMARY KEY,
    episode_id          TEXT REFERENCES episodes(episode_id),
    time_utc            TEXT NOT NULL,
    source              TEXT NOT NULL CHECK (source IN ('live', 'replay')),
    configuration       TEXT NOT NULL,
    previous_status     TEXT NOT NULL,
    new_status          TEXT NOT NULL,
    predicted_class     TEXT,
    class_scores_json   TEXT,       -- JSON: {"normal": 0.1, "interference": 0.05, "gas": 0.8, "smoke": 0.05}
    aps                 REAL,       -- 0.0 - 100.0
    aps_band            TEXT,       -- low | moderate | high
    fired_rules_json    TEXT,       -- JSON: {"R3": 0.85, "R6": 0.60}
    feature_values_json TEXT,       -- JSON snapshot of FeatureWindow
    fusion_cell         TEXT,       -- e.g. "gas:high"
    override_applied    INTEGER NOT NULL DEFAULT 0 CHECK (override_applied IN (0, 1)),
    health_cause        TEXT,       -- e.g. "No data from sensor node for 6s"
    explanation_text    TEXT NOT NULL,
    model_version       TEXT NOT NULL,
    rule_config_version TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_time ON event_log(time_utc);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id       TEXT PRIMARY KEY,
    time_utc       TEXT NOT NULL,
    action         TEXT NOT NULL CHECK (action IN ('confirm', 'mute', 'mute_expired', 'mark_false_alarm', 'login', 'config_change')),
    episode_id     TEXT REFERENCES episodes(episode_id),
    operator_role  TEXT NOT NULL CHECK (operator_role IN ('operator', 'supervisor', 'maintainer', 'experimenter', 'system')),
    note           TEXT DEFAULT ''
);

-- Enforce strict append-only audit log (FR-HR-06)
CREATE TRIGGER IF NOT EXISTS trg_audit_no_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_no_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;
```

### 3.3 Frozen Pydantic Interface Contracts (`src/aeroguard/schemas.py`)

All module boundaries communicate through strictly validated Pydantic v2 models (`NFR-M-07`):

| Contract | Producer → Consumer | Key Fields & Constraints |
| --- | --- | --- |
| **`TelemetryMessage`** | Node / Replay → Module 1 (`app.py`) | `device_id: str`, `fw_version: str`, `seq: int >= 0`, `uptime_ms: int >= 0`, `g_raw: int [0..4095]`, `t_c: float [-40..80] \| None`, `h_rh: float [0..100] \| None`, `dht_ok: bool` (validator enforces `t_c is None and h_rh is None` when `dht_ok=False`, and non-null when `dht_ok=True`). |
| **`HealthState`** | Module 1 (`health.py`) → Module 1 & 3 | `status: Literal['OK', 'WARMING_UP', 'UNAVAILABLE', 'FAULT']`, `cause: str \| None`, `warmup_remaining_s: int`, `seconds_since_last_msg: float`. |
| **`FeatureWindow`** | Module 2 (`features.py`) → Module 2 (ML) & Module 3 (Fuzzy/Explain) | `is_complete: bool`, `sample_count: int`, `clean_air_ref: float`, `g_mean: float`, `g_std: float`, `g_max: float`, `gas_dev_pct: float`, `gas_rate_pct_s: float`, `t_mean: Optional[float]`, `t_dev: Optional[float]`, `temp_rate_c_min: Optional[float]`, `h_mean: Optional[float]`, `h_dev: Optional[float]`, `hum_rate_rh_s: Optional[float]`. |
| **`PredictionResult`** | Module 2 (`classifier.py`) → Module 3 (`decision.py`) | `predicted_class: Literal['normal', 'interference', 'gas', 'smoke']`, `model_scores: dict[str, float]`, `model_version: str`. |
| **`FuzzyResult`** | Module 3 (`fuzzy.py`) → Module 3 (`decision.py`, `explain.py`) | `aps: float [0..100]`, `aps_band: Literal['low', 'moderate', 'high']`, `fired_rules: dict[str, float]` (only rules with firing strength > 0). |
| **`DecisionResult`** | Module 3 (`decision.py` + `explain.py`) → Module 1 (`storage.py` & API) | `status: SystemStatus` (7-state enum), `episode_id: str \| None`, `aps: float \| None`, `aps_band: str \| None`, `fired_rules: dict[str, float]`, `fusion_cell: str \| None`, `override_applied: bool`, `health_cause: str \| None`, `explanation_text: str`, `rule_config_version: str`. |

### 3.4 Dataset Recording & Configuration Files

- **Immutable Recording CSV (`data/raw/<session_id>.csv`, Section 5.2):**
  `received_at_utc, session_id, trial_id, device_id, seq, uptime_ms, g_raw, t_c, h_rh, dht_ok, label, sub_label, stimulus_onset`
  - Raw CSVs are never edited (`FR-DC-08`); label corrections are stored separately in `data/labels/<session_id>_corrections.csv`.
- **Version-Controlled Configuration (`config/`, `NFR-M-06`, `NFR-S-07`):**
  - `config/system.yaml`: `warmup_seconds`, `stale_g_seconds: 5`, `stale_th_seconds: 10`, `pinned_g_count: 5`, `window_seconds: 10`, `hop_seconds: 1`, `min_completeness: 0.8`, `mute_duration_seconds: 300`, `episode_end_non_alert_windows: 3`, `active_configuration: hybrid`.
  - `config/fuzzy.yaml`: Universes, `trapmf`/`trimf` vertices for `gas_dev`, `gas_rate`, `hum_rate`, `temp_rate`, `aps`, band cut-offs (`35`, `65`), and rule definitions `R1`–`R6` with human-readable descriptions.
  - `config/fusion.yaml`: `override_gas_dev_pct: 60.0` and the 3×3 `fusion_table` mapping `(predicted_class, aps_band) -> SystemStatus`.
  - **Traceability (`DR-05`):** At startup, `config_loader.py` computes a deterministic SHA-256 hash (`rule_config_version`) across `system.yaml`, `fuzzy.yaml`, and `fusion.yaml` and logs it on every `event_log` record.

---

## 4. Cognitive Reasoning Pipeline & State Machines (`CMP-3`)

### 4.1 Shared Temporal Feature Extraction (`features.py`)

A single implementation serves live operation, replay, training, and evaluation (`FR-FE-06`):

- **Windowing:** Sliding window $W = 10\,\text{s}$, hop $H = 1\,\text{s}$ (`FR-FE-01`). Marked `is_complete = False` if fewer than 80% of expected $G$ samples ($< 8$ samples at 1 Hz) are present (`FR-FE-07`).
- **Clean-Air Reference ($G_{\text{ref}}$):** Exponential or rolling mean of $G$ updated **only** while system status is `NORMAL`; strictly **frozen** in all other statuses (`FR-FE-05`) so that a slow leak or interference never poisons the baseline.
- **Feature Formulas (`FR-FE-02`–`04`):**
  - `gas_dev_pct` $= \max\!\left(0,\; \frac{\bar{G}_W - G_{\text{ref}}}{4095} \times 100\right)$ (% of ADC full scale)
  - `gas_rate_pct_s` $= \frac{\text{slope}(G_W)}{4095} \times 100$ (% FS/s via linear regression over window timestamps)
  - `g_mean`, `g_std`, `g_max` (raw ADC units)
  - `t_mean`, `t_dev` $= T_{\text{end}} - T_{\text{start}}$, `temp_rate_c_min` $= \text{slope}(T_W) \times 60$ (°C/min)
  - `h_mean`, `h_dev` $= H_{\text{end}} - H_{\text{start}}$, `hum_rate_rh_s` $= \text{slope}(H_W)$ (%RH/s)

### 4.2 ML Classifier (`classifier.py` & `train.py`)

- **Classes:** 4-class classification — `normal`, `interference` (sub-labels `steam`, `ethanol`), `gas` (unignited butane), `smoke` (incense proxy).
- **Models Evaluated:** Random Forest (primary), Logistic Regression (reference), SVM (alternative) — all wrapped inside a `scikit-learn` `Pipeline` (`StandardScaler` fit on training folds only, `FR-ML-05`).
- **Leakage-Free Validation:** 2 complete sessions locked as held-out test set before any tuning (`FR-ML-04`); `GroupKFold` grouped by `session_id` on remaining sessions (`FR-ML-03`).
- **Output Semantics:** Returns `predicted_class` + `model_scores` (explicitly labelled as *model scores*, never *probability of danger* per `FR-ML-06` and `NFR-R-05`).

### 4.3 Mamdani Fuzzy Inference Engine (`fuzzy.py`)

- **Inputs:** `gas_dev` (%FS, 0–100), `gas_rate` (%FS/s, 0–10), `hum_rate` (%RH/s, 0–5), `temp_rate` (°C/min, 0–6).
- **Output:** Alert Priority Score (`APS`, 0–100) via **centroid defuzzification**, mapped to bands: `low` ($< 35$), `moderate` ($35 \le \text{APS} < 65$), `high` ($\ge 65$).
- **Rule Base (`R1`–`R6`, stored in `config/fuzzy.yaml`):**
  - **R1:** `gas_dev=low ∧ gas_rate=slow ∧ hum_rate=stable` → `APS=low`
  - **R2:** `gas_dev=low ∧ hum_rate=rapid ∧ temp_rate=stable` → `APS=low` (humidity interference)
  - **R3:** `gas_rate=rapid ∧ (gas_dev=moderate ∨ high) ∧ temp_rate=stable` → `APS=high` (rapid gas-like rise)
  - **R4:** `(gas_dev=moderate ∨ high) ∧ temp_rate=rising` → `APS=high` (heat-associated abnormal event)
  - **R5:** `gas_dev=moderate ∧ gas_rate=slow ∧ temp_rate=stable` → `APS=moderate` (persistent moderate response)
  - **R6:** `gas_dev=high` → `APS=high` (fuzzy safety floor)
- **Observability (`FR-FZ-06`):** Every evaluation returns `{rule_id: firing_strength}` for faithful explanation generation.

### 4.4 Decision Precedence, 3×3 Fusion Table & State Machine (`decision.py`)

Decision evaluation follows strict top-down precedence (`FR-DR-01`):
1. **Device Health (`UNAVAILABLE` > `FAULT` > `WARMING_UP`):** Always overrides ML/Fuzzy outputs. After warm-up completes, if the initial 10 s sliding window is still incomplete (`< 80%` expected `G` samples or missing `T`/`H`, `FR-FE-07` / `FR-DH-05`), `decision.py` safely transitions to `REVIEW_REQUIRED` (never `NORMAL`) until a complete window is available.
2. **Safety Override (`FR-DR-03`):** If `gas_dev_pct > 60%` FS, immediately force `ALERT` regardless of classifier prediction (`FT-14`).
3. **Fail-Safe & Hybrid 3×3 Fusion Table (`NFR-R-01`, `FR-DR-02`):** Missing ML model artefacts in `hybrid`/`ml_only` modes fail safe to `FAULT` (`NFR-R-01`); unmatched zero-rule fuzzy evaluations (`fired_rules == {}`) route conservatively to `REVIEW_REQUIRED` (`fusion_cell="no_rule_fired"`). Otherwise, the 3×3 table applies:

| Classifier Prediction | APS `low` (<35) | APS `moderate` (35–<65) | APS `high` (≥65) |
| --- | :---: | :---: | :---: |
| **`normal`** | `NORMAL` | `REVIEW_REQUIRED` | `REVIEW_REQUIRED` |
| **`interference`** | `MONITORING` | `REVIEW_REQUIRED` | `REVIEW_REQUIRED` |
| **`gas` or `smoke`** | `REVIEW_REQUIRED` | **`ALERT`** | **`ALERT`** |

- **Stateless Interference (`FR-DR-04`):** An `interference` prediction applies to the current window only; it never suppresses or delays a subsequent `ALERT` (`FT-13`).

```mermaid
stateDiagram-v2
    [*] --> UNAVAILABLE : Backend Boot (FR-BE-10)

    UNAVAILABLE --> WARMING_UP : Valid Telemetry Arrives / Node Reboot
    WARMING_UP --> NORMAL : Warm-up Complete & Window Complete
    WARMING_UP --> FAULT : G Pinned (5x) or T/H Stale (>10s)
    WARMING_UP --> UNAVAILABLE : No Telemetry > 5s

    state "Operational Reasoning States" as OP {
        NORMAL --> MONITORING : Fusion (interference + low APS)
        NORMAL --> REVIEW_REQUIRED : Mixed / Unusual Evidence
        NORMAL --> ALERT : Fusion (gas/smoke + mod/high) OR Override >60% FS

        MONITORING --> NORMAL : Clean Air Restored
        MONITORING --> REVIEW_REQUIRED : APS Rises
        MONITORING --> ALERT : Immediate Escalation (Stateless FR-DR-04)

        REVIEW_REQUIRED --> NORMAL : Evidence Clears
        REVIEW_REQUIRED --> ALERT : Hazard Confirmed / Override

        ALERT --> NORMAL : 3 Consecutive Non-ALERT Windows (Episode Ends)
        ALERT --> REVIEW_REQUIRED : Evidence Drops (Counts toward 3-win end)
        ALERT --> MONITORING : Interference Only (Counts toward 3-win end)
    }

    OP --> FAULT : G Pinned (0/4095 x5) / T-H Stale >10s / Pipeline Exception
    OP --> UNAVAILABLE : No Valid Telemetry > 5s
    OP --> WARMING_UP : Node Reboot Detected (uptime_ms or seq drop)

    FAULT --> NORMAL : Fault Clears & Valid Window (Auto-Recovery FR-DH-06)
    FAULT --> UNAVAILABLE : No Valid Telemetry > 5s
    FAULT --> WARMING_UP : Node Reboot Detected
```

### 4.5 Faithful Explanation Generator (`explain.py`)

- Deterministic template engine — **no LLM at runtime**, zero ungrounded text (`FR-EX-03`).
- Every non-`NORMAL` status outputs plain-language text citing:
  1. Key measurements and their direction (from `FeatureWindow`),
  2. Classifier predicted class (cautious wording: *"predicted"*, *"possible"*),
  3. Fired fuzzy rules by ID and human-readable description (from `config/fuzzy.yaml`),
  4. Fusion cell / override notice (if `override_applied=True`, shows classifier prediction separately per `FR-EX-07`) or exact health cause (`FR-EX-06`),
  5. Recommended human action.
- Verified automatically across 100% of evaluation logs by `test_explanation_faithfulness.py` (`C6`).

---

## 5. API Design & Runtime Data Flow

### 5.1 REST API Contract (`CMP-2`)

| Method & Endpoint | Auth | Caller | Purpose |
| --- | --- | --- | --- |
| `POST /api/v1/telemetry` | `X-Device-Key` | USB Serial Bridge / `replay.py` | Ingest & validate 1 Hz telemetry; returns `{status, muted, episode_id}` for node LED/buzzer. |
| `POST /api/v1/auth/login` | Username/Password | Vue.js Dashboard | Issue session token; writes `login` entry to `audit_log`. |
| `GET /api/v1/status` | Session Token or `X-Device-Key` | Dashboard / Serial Bridge | Current status, active `episode_id`, `aps`, `aps_band`, `predicted_class`, `model_scores`, `fired_rules`, `explanation_text`, `source` (`live`/`replay`), `mute_remaining_s`, device health. |
| `GET /api/v1/readings?minutes=5` | Session Token | Dashboard | Time-series array of `G`, `T`, `H`, `clean_air_ref` for 5-min live charts (`FR-UI-02`). |
| `GET /api/v1/events?limit=100` | Session Token | Dashboard | Paginated `event_log` joined with `episodes` and `audit_log` review actions (`FR-UI-07`). |
| `GET /api/v1/audit?limit=100` | Session Token | Dashboard | Paginated append-only `audit_log` entries (`login`, `confirm`, `mute`, `mute_expired`, `mark_false_alarm`; tracked in #24). |
| `GET /api/v1/health` | Session Token | Dashboard / Maintainer | Backend uptime, last message UTC, rejected/duplicate/out-of-order counters, active config hash & model version (`FR-BE-09`). |
| `POST /api/v1/episodes/{id}/confirm` | Session Token | Dashboard | Records operator confirmation in `episodes` & `audit_log` (`FR-HR-01`). |
| `POST /api/v1/episodes/{id}/mute` | Session Token | Dashboard | Starts 5-min episode-scoped buzzer mute (`FR-HR-02`–`04`); never alters status, LED, or logging. |
| `POST /api/v1/episodes/{id}/false-alarm` | Session Token | Dashboard | Marks episode as suspected false alarm with length-limited, escaped note (`FR-HR-05`, `NFR-S-06`). |
| `GET /api/v1/replay/samples` | Session Token | Dashboard | Lists validated `.csv` filenames in `data/samples/` for the Vue.js replay selector (tracked in #24). |
| `GET /api/v1/replay/status` | Session Token | Dashboard | Returns current `ReplayControlResponse` (`running`, `filename`, `speed`, `processed_rows`; tracked in #24). |
| `POST /api/v1/replay/{start\|stop}` | Session Token | Dashboard | Starts or stops 1x replay of a validated sample CSV from `data/samples/` (`source="replay"`; read-only wrt detection configs per `NFR-S-07`). |

### 5.2 Live Ingestion, Alert & Human-Mute Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    participant ESP as ESP32 + Serial Bridge (CMP-1)
    participant BE as FastAPI Backend (CMP-2)
    participant COG as Cognitive Pipeline (CMP-3)
    participant DB as SQLite WAL
    participant UI as Vue.js Dashboard (CMP-4)

    ESP->>BE: POST /api/v1/telemetry (X-Device-Key, g_raw, t_c, h_rh, seq, uptime_ms)
    BE->>BE: Validate Pydantic + Check Seq/Reboot + Stamp UTC
    BE->>DB: INSERT INTO telemetry
    BE->>BE: Update DeviceHealthMonitor
    BE->>COG: Push sample → Compute FeatureWindow (10s/1s)
    par Parallel Cognitive Evaluation
        COG->>COG: ML Classifier → predicted_class + model_scores
    and
        COG->>COG: Mamdani Fuzzy → APS + fired_rules
    end
    COG->>COG: Decision Precedence (Health → Override → 3x3 Fusion) + Episode Update
    COG->>COG: Generate Faithful Explanation
    COG-->>BE: DecisionResult (status=ALERT, episode_id=EP-42)
    alt Status Changed
        BE->>DB: INSERT INTO episodes / event_log
    end
    BE-->>ESP: 200 OK {status: "ALERT", muted: false}
    ESP->>ESP: Blink Red LED (4 Hz) + Sound Buzzer

    UI->>BE: GET /api/v1/status & /readings (1 Hz Poll)
    BE-->>UI: Status=ALERT, Explanation, 5-min G/T/H, Mute=false
    UI->>BE: POST /api/v1/episodes/EP-42/mute (Operator clicks Mute)
    BE->>DB: UPDATE episodes SET muted_until_utc=+5m; INSERT INTO audit_log
    BE-->>UI: 200 OK {muted_remaining_s: 300}

    ESP->>BE: Next 1 Hz POST /api/v1/telemetry
    BE-->>ESP: 200 OK {status: "ALERT", muted: true}
    ESP->>ESP: Keep Red LED Blinking; Silence Buzzer Only
```

---

## 6. Security, Reliability, Fail-Safe & Responsible AI Matrix

### 6.1 Security & Privacy Architecture (`NFR-S-01`–`07`, `DR-04`)

- **Network Boundary:** Backend binds strictly to `127.0.0.1` or local classroom LAN; no public internet exposure, no cloud APIs.
- **Authentication:** `X-Device-Key` shared secret on telemetry; username/password login on dashboard; all credentials loaded exclusively from untracked `.env` (`.gitignore`d).
- **Input Sanitization & Immutability:** Strict Pydantic validation on telemetry and CSV replay; free-text false-alarm notes are length-limited (e.g. ≤ 280 chars) and HTML-escaped on display; detection configs (`config/*.yaml`) and ML models (`models/`) are **read-only at runtime** and cannot be altered via API or dashboard (`NFR-S-07`, `FR-HR-07`–`08`).
- **Privacy by Design:** Zero personal data (no names, audio, video, or IP tracking); `audit_log` records operator **role** only (`DR-04`).

### 6.2 Fail-Safe & Fault-Handling Mapping (`FT-01`–`FT-17`)

| Failure Scenario | Architectural Safeguard | Resulting State |
| --- | --- | --- |
| Backend boots before node (`FR-BE-10`) | Initial health state = `UNAVAILABLE` | `UNAVAILABLE` (never `NORMAL`) |
| Node unplugged / transport lost (`FT-02`, `FT-09`) | Backend 5 s stale timer; ESP32 10 s watchdog | Backend: `UNAVAILABLE`; ESP32: Connection Lost LED |
| Node reboots (`FT-03`) | `uptime_ms` or `seq` drop triggers `WARMING_UP` | `WARMING_UP` → auto-resumes `NORMAL` |
| MQ-2 pinned at 0/4095 (5×) or DHT22 null >10 s (`FT-04`, `FT-05`) | `DeviceHealthMonitor` overrides reasoning | `FAULT` with explicit cause logged |
| Malformed / out-of-range / unauthenticated payload (`FT-06`, `FT-07`) | FastAPI auth + Pydantic HTTP 422 rejection | Rejected & counted; pipeline untouched |
| Internal exception in ML/Fuzzy/Decision (`FT-16`, `NFR-R-01`) | `pipeline_runner.py` `try/except` fail-safe wrapper | `FAULT`; backend stays alive |
| Backend crashes while dashboard open (`FT-10`) | Vue.js API client timeout catches connection error | "Backend Unavailable" screen (hides stale status) |
| High gas (>60% FS) misclassified as `normal` (`FT-14`) | Hard-coded precedence Safety Override | `ALERT` with explicit override explanation |

### 6.3 Replay & Three-Way Evaluation Architecture (`CMP-5`)

- **`replay.py` & Replay Control Panel:** Validates CSV schema (`FT-15`), then streams rows into the **exact same** `Ingestion → Health → Features → Reasoning` pipeline at `1x` real-time (launched via CLI or the Vue.js Replay control panel for classroom demos such as `DS-06` smoke replay, while `record.py` remains CLI) or `max` speed (offline evaluation), stamping `source="replay"` on all events and triggering the prominent **REPLAY MODE** dashboard banner (`FR-UI-09`).
- **Hardware-Free Development Workflow:** Before physical sensor recordings are ready, `serial_bridge.py --mock`, `data/samples/` replays, and a clearly tagged `v0-synthetic` placeholder ML model allow end-to-end software development and testing without mixing synthetic files into `data/raw/`.
- **`evaluate.py`:** Runs four configurations identically over the 2 locked held-out sessions:
  1. `fixed_threshold` (baseline tuned on training folds only),
  2. `ml_only` (ML classifier + shared episode rule),
  3. `hybrid` (ML + Mamdani Fuzzy + 3×3 Fusion + Override),
  4. `fuzzy_only` (ablation study, `FR-EV-07`).
  Outputs per-class P/R/F1, Macro F1 (`C2`), hazard recall + 95% CI (`C1`), interference false alarms by sub-label (`C3`), median/p95 latency (`C4`), subgroup breakdowns (`RAI-03`), and full FN/FA error-analysis table with `explanation_text` (`FR-EV-05`).
