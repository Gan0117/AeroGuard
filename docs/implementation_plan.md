# AeroGuard — Complete Implementation Plan (Shared Hardware + 3 Software Modules)

| Field | Details |
| --- | --- |
| **Project** | AeroGuard: An Explainable Multi-Sensor System for Gas and Smoke Event Screening |
| **Course** | SCSE3103 Cognitive Computing (Semester I 2026/2027) |
| **Team (Group DNF)** | Tan Choon Da · Lee Ming Da · Gan Rui En |
| **Collaboration Model** | **Hardware & Physical Data Collection = Joint (All 3)** · **Software = 3 Independent Modules** |
| **Basis** | `requirement.md` (v0.2) & `SCSE3103_Cognitive_Computing_Project_Instruction_ver1.0.md` |
| **Plan Date** | 14 December 2026 |
| **Key Deadlines** | Design & PoC: **21 Dec 2026** · Evaluation: **11 Jan 2027** · Final Release, Report & Demo: **21 Jan 2027** |

---

## 1. Architecture, Repository Layout & Interface Contracts

With **Hardware (`CMP-1`) and physical data collection done together**, software work splits cleanly into **3 balanced, decoupled modules** communicating through frozen contracts (`NFR-M-07`).

### 1.1 Repository Structure

```text
aeroguard/
├── firmware/                      # [Shared Hardware] ESP32 C++ via VS Code + PlatformIO (CMP-1)
│   └── aeroguard_node/
│       ├── platformio.ini
│       └── src/main.cpp
├── config/                        # [Shared Config] Version-controlled parameters (NFR-M-06, NFR-S-07)
│   ├── system.yaml                # Warm-up, stale/fault limits, window/hop, mute duration, episode end
│   ├── fuzzy.yaml                 # Membership functions, APS band cut-offs, R1–R6 definitions
│   ├── fusion.yaml                # 3x3 hybrid fusion table & safety override threshold
│   └── .env.example               # Template for AEROGUARD_DEVICE_KEY, AEROGUARD_DASHBOARD_USER, AEROGUARD_DASHBOARD_PASSWORD (never commit real .env)
├── src/aeroguard/
│   ├── schemas.py                 # [Shared Contract] Pydantic models (Telemetry, FeatureWindow, Decision, EventLog, AuditLog)
│   ├── backend/                   # [Module 1] Backend, Health, Storage, Security & Replay (CMP-2)
│   │   ├── app.py                 # FastAPI REST API
│   │   ├── auth.py                # X-Device-Key & dashboard login auth
│   │   ├── config_loader.py       # Typed YAML config loader + version hash (DR-05)
│   │   ├── health.py              # DeviceHealthMonitor (WARMING_UP / UNAVAILABLE / FAULT)
│   │   ├── storage.py             # SQLite (WAL) for telemetry, event_log, append-only audit_log
│   │   ├── pipeline_runner.py     # Fail-safe orchestrator calling Module 2 + Module 3
│   │   ├── replay.py              # Real-time (1x) & max-speed CSV replay through exact live pipeline
│   │   └── serial_bridge.py       # USB Serial (115200 baud) <-> FastAPI bridge + --mock live simulator
│   ├── ml/                        # [Module 2] Features, ML Classifier, Baselines & Evaluation (CMP-3a / CMP-5)
│   │   ├── features.py            # Shared sliding window, clean-air ref, ΔG/Δt, ΔT/Δt, ΔH/Δt
│   │   ├── classifier.py          # Inference wrapper (predicted class + model_scores)
│   │   ├── train.py               # Reproducible GroupKFold training + Model Card generator
│   │   ├── baselines.py           # Fixed-threshold & ML-only baselines
│   │   ├── synthetic.py           # Synthetic session generator for hardware-free PoC/testing
│   │   ├── record.py              # Session/trial recording & labelling CLI
│   │   └── evaluate.py            # 3-way comparison + fuzzy ablation + full metrics/error report
│   └── reasoning/                 # [Module 3] Fuzzy Engine, Decision Rules & Explanations (CMP-3b)
│       ├── fuzzy.py               # Mamdani inference, centroid APS, per-rule firing strengths
│       ├── decision.py            # Precedence (Health -> Override -> Fusion), episode state machine
│       └── explain.py             # Faithful plain-language explanation generator
├── frontend/                      # [Module 3] Vue.js (Vite) Dashboard (CMP-4): live status, charts, oversight, history & 1x Replay panel
├── models/                        # [Module 2] Versioned model artefacts + model_card.json
├── data/
│   ├── raw/                       # [Shared] Immutable raw session CSVs
│   ├── labels/                    # [Module 2] Separate label-correction files (FR-DC-08)
│   └── samples/                   # [Shared] Sample CSVs committed for hardware-free replay (FR-RP-05)
├── tests/
│   ├── unit/                      # pytest unit tests per module (NFR-M-02)
│   ├── fault/                     # Automated FT-01 to FT-17 suite (FR-EV-08)
│   └── regression/                # Fuzzy S1–S5 & explanation faithfulness (C6) tests
├── docs/                          # User guide, data dictionary, data sheet, contribution logs
├── requirements.txt               # Pinned dependencies (NFR-M-01)
└── README.md                      # Clean-checkout setup & replay demo instructions
```

### 1.2 Frozen Module Interfaces (Parallel Development Contract)

| Boundary | Producer → Consumer | Contract |
| --- | --- | --- |
| **Telemetry Ingest** | Shared Node → Module 1 | USB Serial JSON line (115200 baud) forwarded via local bridge to `POST /api/v1/telemetry` with `X-Device-Key` + `TelemetryMessage` fields (`device_id`, `fw_version`, `seq`, `uptime_ms`, `g_raw`, `t_c`, `h_rh`, `dht_ok`). |
| **Feature Vector** | Module 2 (`features.py`) → Module 2 (ML) & Module 3 (Fuzzy/Explain) | `FeatureWindow`: `is_complete`, `sample_count`, `g_mean`, `g_std`, `g_max`, `gas_dev_pct`, `gas_rate_pct_s`, `t_mean`, `t_dev`, `temp_rate_c_min`, `h_mean`, `h_dev`, `hum_rate_rh_s`, `clean_air_ref`. |
| **Classifier Output** | Module 2 (`classifier.py`) → Module 3 (`decision.py`) | `PredictionResult`: `predicted_class` (`normal`/`interference`/`gas`/`smoke`), `model_scores: dict[str, float]`, `model_version: str`. |
| **Reasoning Output** | Module 3 (`decision.py` + `explain.py`) → Module 1 (`storage.py` & API) | `DecisionResult`: `status` (7-state enum), `episode_id`, `aps`, `aps_band`, `fired_rules`, `fusion_cell`, `override_applied`, `health_cause`, `explanation_text`, `rule_config_version`. |
| **Backend ↔ Dashboard / Node API** | Module 1 ↔ Module 3 & Shared Node | `GET /api/v1/status`, `GET /api/v1/readings?minutes=5`, `GET /api/v1/events`, `GET /api/v1/audit` (#24), `GET /api/v1/health`, `POST /api/v1/episodes/{id}/{confirm\|mute\|false-alarm}`, `GET /api/v1/replay/samples` (#24), `GET /api/v1/replay/status` (#24), `POST /api/v1/replay/{start\|stop}`. |

### 1.3 Hardware-Free Development Workflow (Before Physical Sensors Arrive)

Until the ESP32 + MQ-2 + DHT22 hardware is wired and real sessions are collected, all three software modules can be built, integrated, and tested end-to-end without hardware:
- **Live Telemetry Simulation (`serial_bridge.py --mock`):** Emits 1 Hz `TelemetryMessage` payloads directly to `POST /api/v1/telemetry` across `clean_air`, `steam`, `ethanol`, `gas`, `smoke`, `dht_fail`, `g_pinned`, and `reboot` scenarios.
- **CSV Replay (`replay.py` + `data/samples/`):** Streams sample recordings (such as `TEST_MOCK_01.csv`) through the exact live pipeline with `source="replay"`.
- **Placeholder ML Model (`v0-synthetic`):** Train a clearly tagged `models/model_v0_synthetic.joblib` + `model_card` on synthetic CSVs kept outside `data/raw/` so the hybrid pipeline, dashboard, and tests run end-to-end immediately; replace with real models once `data/raw/` physical sessions are recorded.

---

## 2. Joint Hardware Track (All 3 Members Together)

**Requirements Covered:** `FR-SN-01`–`11`, `FR-LI-01`–`04`, `FR-DC-05`, `DS-01`–`DS-07`

Doing hardware and physical data collection together avoids single-person hardware bottlenecks and ensures all 3 members can debug and answer Q&A during the live demo.

1. **Circuit Wiring & Safety Check (`FR-SN-01`, `OI-12`):**
   - Wire ESP32 + MQ-2 (via 10 kΩ / 15 kΩ voltage divider) + DHT22 + single RGB LED (common cathode, 3 × 220 Ω) + buzzer.
   - Measure divider output with a multimeter before connecting ESP32 ADC to verify voltage ≤ 3.3 V; save measurement photo/log.
   - Use the decided single RGB LED colour/blink mapping on `GPIO 25/26/27` for the 5 indicator groups (`FR-LI-01`, `OI-12`).
2. **ESP32 Firmware Bring-Up (`FR-SN-02`–`11`, `OI-01`, `OI-02`):**
   - Implement non-blocking 1 Hz MQ-2 sampling + 0.5 Hz DHT22 sampling (`dht_ok=false` & `null` on read failure, never resend stale values).
   - Send JSON telemetry with `device_id`, `fw_version`, monotonic `seq`, `uptime_ms` from 0.
   - Implement status polling/receiving for LED + buzzer (buzzer sounds **only** in `ALERT` when not muted; 10 s no-backend watchdog shows "connection lost", never `NORMAL`; auto-reconnect without manual reset).
   - Measure MQ-2 warm-up stability curve during pilot to set `warmup_seconds` in `config/system.yaml`.
3. **Joint Physical Data Collection Sessions (`FR-DC-05`, `OI-06`, `OI-07`):**
   - Run **≥ 8 sessions across ≥ 4 days** using Module 2's recording CLI (`record.py`) to collect **150–160 balanced sequences** (clean air, warm-water steam, 70% ethanol mist, unignited butane, and approved incense smoke proxy — strictly no open flame/ignition).
   - One person operates stimulus/ventilation, one manages the CLI labels/onset markers, one monitors live readings & recovery tolerance.

---

## 3. Three Software Modules (Parallel Work Split)

---

### MODULE 1 — Backend Core, Device Health, Storage, Security & Replay
**Suggested Lead:** Tan Choon Da  
**Requirements Covered:** `FR-BE-01`–`10`, `FR-DH-01`–`06`, `FR-RP-01`–`05`, `NFR-P-03`, `NFR-R-01`–`04`, `NFR-S-01`–`07`, `DR-01`–`05`, Sections `5.1`, `5.3`, `5.4`

#### Deliverables
1. **Shared Schemas & Config Loader (`schemas.py`, `config_loader.py`):**
   - Strict Pydantic validation (`FR-BE-01`, `FR-BE-02`): `g_raw` ∈ `[0, 4095]`, `t_c` ∈ `[-40, 80]` or `None`, `h_rh` ∈ `[0, 100]` or `None`, `dht_ok` consistency. Reject invalid payloads (HTTP 422), log & count, never pass to reasoning.
   - Load `system.yaml`, `fuzzy.yaml`, `fusion.yaml` with version hash so every logged decision is traceable (`DR-05`, `NFR-M-06`).
2. **Ingestion, Health Monitor & Fail-Safe Runner (`app.py`, `health.py`, `pipeline_runner.py`):**
   - Boot in safe state `UNAVAILABLE` (`FR-BE-10`); stamp UTC receipt time (`FR-BE-03`).
   - Discard duplicate & out-of-order `seq` with counters (`FR-BE-04`); detect node reboot on `uptime_ms` or `seq` drop and re-enter `WARMING_UP` (`FR-BE-05`, `NFR-R-03`).
   - **Device-Health State Machine (`FR-DH-01`–`06`):**
     - `UNAVAILABLE`: no valid telemetry for > 5 s.
     - `FAULT`: `g_raw` pinned at 0 or 4095 for 5 consecutive samples, OR `t_c`/`h_rh` null/stale for > 10 s (T/H reused at most 10 s).
     - `WARMING_UP`: configurable warm-up period after power-up/reboot.
     - Health strictly overrides reasoning outputs; auto-recovers without restart and logs fault start/end/cause.
   - **Fail-safe wrapper (`NFR-R-01`, `NFR-R-02`):** Catch any internal reasoning exception → set status `FAULT` (never `NORMAL`), keep backend running.
3. **Local Persistence & REST API (`storage.py`, `app.py`):**
   - SQLite (WAL mode) storing `telemetry`, `event_log` (Section 5.3), and **append-only `audit_log`** (Section 5.4, role-only, no personal data `DR-04`).
   - Endpoints: `POST /api/v1/telemetry`, `GET /api/v1/status`, `GET /api/v1/readings?minutes=5`, `GET /api/v1/events`, `GET /api/v1/health`, `POST /api/v1/episodes/{id}/{confirm|mute|false-alarm}` (with auto-expiring 5-min episode-scoped mute timer), and `POST /api/v1/replay/{start|stop}` (allowing the Vue.js Replay control panel to trigger 1x sample demos).
4. **USB Serial Bridge & Mock Simulator (`serial_bridge.py`):**
   - Reads 1 Hz newline-delimited JSON at 115200 baud from the ESP32 COM port, forwards each packet to `POST /api/v1/telemetry` with `X-Device-Key`, and writes `STATUS:<STATE>:<MUTED>\n` back over Serial for LED/buzzer control.
   - Supports `--mock` mode simulating `clean_air`, `steam`, `ethanol`, `gas`, `smoke`, `dht_fail`, `g_pinned`, and `reboot` scenarios for hardware-free live testing.
5. **Security Hardening (`auth.py`, `NFR-S-01`–`07`):**
   - `X-Device-Key` on telemetry (`FR-BE-07`), login auth on dashboard APIs (`NFR-S-01`), secrets via `.env` only, bind to `127.0.0.1`/LAN only, sanitize & length-limit free-text notes, block any runtime modification of detection configs via API.
6. **Replay Engine (`replay.py`, `FR-RP-01`–`05`):**
   - Validate CSV columns/values (reject bad files with clear error, `FT-15`).
   - Feed rows through the **exact same** validation → health → features → reasoning pipeline at `1x` (demo) or `max` (evaluation) speed, tagging all events as `source="replay"`.
   - Curate `data/samples/` for hardware-free demo.
7. **Tests Owned:** Unit tests for ingestion/health/storage/replay + Fault tests `FT-01`–`FT-10`, `FT-15`, `FT-16` + 2-hour continuous soak test (`NFR-P-03`).

---

### MODULE 2 — Data Tooling, Shared Feature Engineering, ML Classifier & Evaluation
**Suggested Lead:** Lee Ming Da  
**Requirements Covered:** `FR-FE-01`–`08`, `FR-ML-01`–`10`, `FR-DC-01`–`04`, `FR-DC-06`–`08`, `FR-DR-06`–`09`, `FR-EV-01`–`08`, `DR-06`, `NFR-E-02`, `NFR-P-01`–`02`, `RAI-02`, `RAI-03`, Section `5.2`

#### Deliverables
1. **Data Collection & Labelling CLI (`record.py`, `FR-DC-01`–`04`, `FR-DC-06`–`08`):**
   - Start/stop sessions with unique `session_id` and setup metadata (date, location, ventilation, warm-up time, notes).
   - Mark trial start/end with `label`, `sub_label` (`steam`/`ethanol`), and `stimulus_onset`.
   - Enforce clean-air recovery gate between trials before allowing next trial start.
   - Save immutable CSVs (Section 5.2); keep corrections in `data/labels/`; maintain `docs/dataset_log.md` and `docs/data_sheet.md` (with UCI Gas Sensor Array Drift Dataset CC BY 4.0 citation).
2. **Shared Feature Extraction Module (`features.py`, `FR-FE-01`–`08`):**
   - Single codebase used by live backend, replay, training, and evaluation (`FR-FE-06`).
   - Configurable 10 s sliding window, 1 s hop; mark incomplete if `< 80%` expected G samples (`FR-FE-07`).
   - Clean-air reference average updated **only** while status is `NORMAL`, frozen in all other statuses (`FR-FE-05`).
   - Features: `G` (mean, std, max, `gas_dev_pct` as %FS, `ΔG/Δt`), `T` & `H` (mean, deviation from window start, `ΔT/Δt` in °C/min, `ΔH/Δt` in %RH/s).
   - Author `docs/data_dictionary.md`.
3. **ML Training, Inference & Baselines (`train.py`, `classifier.py`, `baselines.py`, `FR-ML-01`–`10`, `FR-DR-06`–`09`):**
   - Lock **2 complete sessions** as held-out test set before any tuning (`FR-ML-04`).
   - Use `GroupKFold` by `session_id` on training sessions; fit all scalers inside `scikit-learn` `Pipeline` on training folds only (`FR-ML-03`, `FR-ML-05`).
   - Compare Random Forest (primary), Logistic Regression (reference), SVM (alternative) on laptop CPU; output predicted class + per-class **model scores** (never danger probability).
   - Single-command reproducible training (`--seed 42`) producing versioned `models/model_vX.joblib` + `models/model_card_vX.json` (including CPU train/inference time, `NFR-E-02`).
   - Implement **Fixed-Threshold** baseline (tuned on training folds only) and **ML-Only** baseline sharing the same episode rule.
4. **Automated Evaluation & Report Runner (`evaluate.py`, `FR-EV-01`–`08`):**
   - Single command running `fixed_threshold`, `ml_only`, `hybrid`, and `fuzzy_only` ablation (`FR-EV-07`) on held-out sessions.
   - Report includes: per-class P/R/F1, Macro F1 (`C2`), confusion matrix, overall hazard recall with **95% CI** (`C1`), event-level interference false alarms by sub-label (`C3`), median/p95 software latency (`C4`, ≤ 1 s) & stimulus-to-alert time, separate CV vs held-out tables (`FR-EV-06`), breakdown by sub-label/session/humidity range (`RAI-03`), and full FN/FA error-analysis table with `session_id`, `trial_id`, and `explanation_text` (`FR-EV-05`).
5. **Tests Owned:** Unit tests for `features.py`, `classifier.py`, `baselines.py`, deterministic training reproducibility (`FR-ML-08`), and automated `evaluate.py` smoke test.

---

### MODULE 3 — Fuzzy Engine, Decision Rules, Explanations, Dashboard & Responsible AI
**Suggested Lead:** Gan Rui En  
**Requirements Covered:** `FR-FZ-01`–`08`, `FR-DR-01`–`05`, `FR-DR-08`, `FR-DR-10`, `FR-EX-01`–`07`, `FR-UI-01`–`12`, `FR-HR-01`–`08`, `NFR-U-01`–`04`, `NFR-R-05`, `RAI-01`–`10`

#### Deliverables
1. **Mamdani Fuzzy Inference Engine (`fuzzy.py`, `config/fuzzy.yaml`, `FR-FZ-01`–`08`):**
   - Productionize `fuzzy_rule_simulation.py` (`scikit-fuzzy`, centroid defuzzification → APS 0–100, bands `<35` / `35–<65` / `≥65`).
   - Externalize all membership parameters and rules `R1`–`R6` into `config/fuzzy.yaml`; re-fit using pilot/training data only (never held-out).
   - Return per-rule firing strengths (`{rule_id: strength}`) on every evaluation (`FR-FZ-06`).
   - Keep scenarios `S1`–`S5` as `pytest` regression tests (`FR-FZ-08`).
2. **Decision Layer & Episode State Machine (`decision.py`, `config/fusion.yaml`, `FR-DR-01`–`05`, `FR-DR-08`, `FR-DR-10`):**
   - Precedence: Device Health → Safety Override (`gas_dev_pct > 60%` forces `ALERT`, `FT-14`) → Config-driven 3×3 Fusion Table.
   - Stateless interference rule (`FR-DR-04`, `FT-13`): never suppresses/delays subsequent `ALERT`.
   - Episode state machine: starts on first `ALERT`, ends after 3 consecutive non-`ALERT` windows (`FR-DR-08`).
3. **Faithful Explanation Generator (`explain.py`, `FR-EX-01`–`07`, `NFR-U-02`, `NFR-R-05`):**
   - Deterministic plain-language templates for every non-`NORMAL` status, backed strictly by logged features, fired rule IDs/descriptions, predicted class, fusion cell, override flag, and health cause.
   - Cautious wording ("possible", "predicted"); no internal variable names, no ppm, no danger probability.
   - Automated faithfulness verifier (`tests/regression/test_explanation_faithfulness.py`) checking 100% of logged evaluation decisions (`C6`).
4. **Vue.js Dashboard & Human Oversight (`frontend/`, `FR-UI-01`–`12`, `FR-HR-01`–`08`):**
   - Login gate (`FR-UI-10`, `FT-17`); immediate **"Backend Unavailable"** screen on API failure (`FR-UI-11`, `FT-10`).
   - Permanent non-alarm prototype disclaimer (`FR-UI-08`, `RAI-01`), **REPLAY MODE** badge (`FR-UI-09`), colour + icon + text status banner (`NFR-U-01`), ≥1 Hz auto-refresh (`FR-UI-12`).
   - 5-min live G/T/H charts, predicted class + model scores + APS/band + explanation panel, device-health panel.
   - Active-episode actions: **Confirm**, **Mute Buzzer (5 min countdown; buzzer silent only, status/LED/logging unchanged; new episode after expiry sounds buzzer again)**, **Mark False Alarm** (length-limited escaped note), Event History view, plus a simple **Replay control panel** (`POST /api/v1/replay/{start|stop}`) to launch/stop 1x sample CSV demos (e.g. `DS-06` smoke replay), while data recording/labelling remains in the `record.py` CLI.
5. **Usability & Responsible AI Docs (`NFR-U-03`–`04`, `RAI-01`–`10`):**
   - Write `docs/user_guide.md` (statuses, LED/buzzer patterns, actions, limitations).
   - Run 10-second usability check with ≥ 3 non-team users (`NFR-U-03`).
   - Draft Ethics, Security & Trustworthiness package (intended/excluded use, fairness justification, misuse/muting/tampering, residual risks, AI-use disclosures).
6. **Tests Owned:** Unit tests for `fuzzy.py`, `decision.py`, `explain.py`, `S1`–`S5` regression, `C6` faithfulness suite, and Fault tests `FT-11`–`FT-14`, `FT-17`.

---

## 4. Phased Timeline & Integration Checkpoints (14 Dec 2026 – 21 Jan 2027)

| Phase & Dates | Joint Hardware Track (All 3) | Module 1 (Backend/Health/Replay) | Module 2 (Features/ML/Eval) | Module 3 (Fuzzy/Decision/UI/RAI) | Gate |
| --- | --- | --- | --- | --- | --- |
| **Sprint 1: Bring-Up & PoC**<br>14 – 21 Dec<br>*(Design Due: 21 Dec)* | Wire & verify voltage divider; flash ESP32 firmware; measure MQ-2 warm-up; start multi-session data collection. | Freeze `schemas.py` & `config/`; build FastAPI ingestion, SQLite store, health monitor & `replay.py` v1. | Build `record.py` & `features.py`; finish dataset (≥8 sessions) & lock 2 held-out sessions; initial RF/LR/SVM + fixed-threshold baseline. | Build `fuzzy.py`, `decision.py`, `explain.py` & Vue.js Dashboard v1 (login, status, charts, explanation, disclaimer). | **Gate 1 (20 Dec):** End-to-end PoC working via Replay + Live node; submit Design PDF **21 Dec**. |
| **Sprint 2: Hardening & Human Loop**<br>22 Dec – 4 Jan | Verify LED/buzzer mute sync & 10 s watchdog on physical ESP32; finalize sample CSVs in `data/samples/`. | Add `X-Device-Key`, login auth, reboot recovery, fail-safe wrapper; `FT-01`–`FT-10`, `FT-15`, `FT-16`. | Tune final ML model + baselines on train folds; generate Model Card, Data Dictionary, Data Sheet; build `evaluate.py`. | Add Confirm/Mute/Mark False Alarm + audit view + Backend Unavailable UI; re-fit fuzzy MFs on train folds; `S1`–`S5` & `C6` tests. | **Gate 2 (4 Jan):** All **M** functional requirements integrated; unit & regression tests green. |
| **Sprint 3: Evaluation & Fault Suite**<br>5 – 11 Jan<br>*(Eval Due: 11 Jan)* | Run physical fault demos (`FT-01`–`FT-05`, `FT-09`: unplug node, disconnect DHT22, restart backend). | Run 2-hour soak test (`NFR-P-03`); verify full `FT-01`–`FT-17` pass rate. | Run locked held-out evaluation once (`evaluate.py`); compile C1–C4, subgroup (`RAI-03`) & FN/FA error analysis. | Run `C6` check on full eval set; run 3-person usability test; finish `user_guide.md` & RAI sections. | **Gate 3 (11 Jan):** Evaluation report complete; **17/17** fault tests passing. |
| **Sprint 4: Report, Release & Demo**<br>12 – 21 Jan<br>*(Final Due: 21 Jan)* | Rehearse all 7 demo scenarios (`DS-01`–`DS-07`) + record backup video. | Clean-checkout test on fresh laptop; finalize Architecture/Security/Reliability report sections; tag `v1.0.0-final`. | Finalize Data/ML/Evaluation/Error Analysis report sections & reproducibility check. | Finalize Cognitive Design/UI/RAI/Limitations sections, slides & AI-use statements. | **Gate 4 (19 Jan):** Full dry run; submit tagged release, Report PDF & present **21 Jan**. |

---

## 5. Open Decisions (`OI-01`–`OI-14`) Quick Checklist

- **Decided on 15 Dec:** `OI-01` USB Serial only (115200 baud + local Python HTTP bridge), `OI-12` single common-cathode RGB LED (`GPIO 25` Red, `GPIO 26` Green, `GPIO 27` Blue) with 5 colour/blink patterns, `OI-13` SQLite (WAL) + CSV storage. **Pending pilot curve:** `OI-02` MQ-2 warm-up time.
- **Decide by 17–18 Dec:** `OI-03` 10 s/1 s window, `OI-04` 5 s G / 10 s T&H limits, `OI-05` DHT22 temp signal check, `OI-06`/`OI-07` 4-class separability & safe smoke collection, `OI-10` lock 2 held-out sessions, `OI-09` 60% FS override, `OI-11` 5 min mute & 3 non-`ALERT` episode end.
- **Decide by 20–21 Dec:** `OI-08` re-fitted fuzzy MFs/cut-offs, `OI-14` final classifier selection (RF vs LR vs SVM).
