# AGENTS.md — AeroGuard Engineering Rules & Project Knowledge

This file is the primary operational guide for AI coding agents and contributors working in the **AeroGuard** repository (`SCSE3103 Cognitive Computing`, Semester I 2026/2027, Group DNF).

---

## 1. Project Identity & Hard Scope Boundaries

- **What AeroGuard is:** A local, explainable multi-sensor screening prototype (ESP32 + MQ-2 + DHT22 + Python FastAPI + `scikit-learn` + `scikit-fuzzy` + Vue.js) that combines ML classification, Mamdani fuzzy inference, and explicit decision rules to reduce nuisance alerts without losing gas/smoke sensitivity.
- **Canonical Reference Docs:**
  - Requirements: `docs/requirement.md`
  - Implementation Plan & Work Split: `docs/implementation_plan.md`
  - System Architecture, Data Model & Circuit: `docs/system_architecture.md`
  - Initial Fuzzy Baseline: `Simulation/fuzzy_rule_simulation.py`
- **Strict Out-of-Scope / Forbidden Behaviours:**
  - **NEVER** present or claim AeroGuard is a certified life-safety alarm. Every user-facing status screen must carry the permanent non-alarm prototype disclaimer (`RAI-01`, `FR-UI-08`).
  - **NEVER** display calibrated gas concentrations (`ppm`), "probability of danger", or physical cause as fact (`NFR-R-05`, `FR-EX-05`). Classifier outputs are always labelled **model scores**; `G` is raw ADC response; `APS` (0–100) is relative decision priority.
  - **NEVER** add cloud/external/paid runtime dependencies (`NFR-E-01`) or require a GPU (`NFR-P-04`).
  - **NEVER** collect personal data (names, images, audio, IPs). Log operators by **role only** (`DR-04`).
  - **NEVER** auto-retrain models or mutate thresholds/rules from dashboard user feedback (`FR-HR-07`, `FR-HR-08`, `NFR-S-07`).

---

## 2. Repository Structure & Module Ownership

```text
aeroguard/
├── firmware/aeroguard_node/       # [Shared] ESP32 Arduino C++ (CMP-1)
├── config/                        # [Shared] Versioned YAML configs (system.yaml, fuzzy.yaml, fusion.yaml) + .env.example
├── src/aeroguard/
│   ├── schemas.py                 # [Shared Contract] Frozen Pydantic v2 models
│   ├── backend/                   # [Module 1: CMP-2] FastAPI, auth, config_loader, health, storage (SQLite WAL), pipeline_runner, replay, serial_bridge
│   ├── ml/                        # [Module 2: CMP-3a/5] features, classifier, train, baselines, record, evaluate
│   └── reasoning/                 # [Module 3: CMP-3b] fuzzy, decision, explain
├── frontend/                      # [Module 3: CMP-4] Vue.js (Vite) Dashboard UI
├── models/                        # [Module 2] Versioned model_vX.joblib + model_card_vX.json
├── data/
│   ├── raw/                       # [Shared] Immutable raw session CSVs (NEVER edit in place)
│   ├── labels/                    # [Module 2] Separate label-correction CSVs (FR-DC-08)
│   └── samples/                   # [Shared] Sample CSVs committed for hardware-free replay demo (FR-RP-05)
└── tests/
    ├── unit/                      # Per-module pytest unit tests (NFR-M-02)
    ├── fault/                     # Automated FT-01 to FT-17 fault/recovery suite (FR-EV-08)
    └── regression/                # Fuzzy S1–S5 & 100% explanation faithfulness (C6) tests
```

- **Frozen Contract Rule (`NFR-M-07`):** Do not rename or remove fields in `src/aeroguard/schemas.py` (`TelemetryMessage`, `HealthState`, `FeatureWindow`, `PredictionResult`, `FuzzyResult`, `DecisionResult`) or REST API routes without updating all producing/consuming modules and tests in the same PR.

---

## 3. Non-Negotiable System & Safety Invariants

Every change to backend, ML, fuzzy, decision, or UI code **must** preserve these invariants:

### 3.1 Decision Precedence & Fail-Safe Behaviour
1. **Strict Precedence (`FR-DR-01`):**
   `Device Health (UNAVAILABLE > FAULT > WARMING_UP)` → `Safety Override (gas_dev_pct > 60% FS → ALERT)` → `3×3 Hybrid Fusion Table`.
2. **Fail-Safe Defaults (`FR-BE-10`, `NFR-R-01`, `NFR-R-02`):**
   - Backend boots in `UNAVAILABLE` until valid telemetry arrives.
   - `pipeline_runner.py` wraps reasoning in `try/except`: any internal exception sets status to `FAULT` (never `NORMAL`) and keeps the backend running.
   - Dashboard must immediately display **"Backend Unavailable"** when API calls fail — never show stale status (`FR-UI-11`, `FT-10`).
3. **Device-Health Rules (`FR-DH-01`–`06`):**
   - `UNAVAILABLE`: no valid telemetry for `> 5 s`.
   - `FAULT`: `g_raw` pinned at `0` or `4095` for `5` consecutive samples, OR `t_c`/`h_rh` null/stale for `> 10 s` (T/H may be reused at most 10 s).
   - `WARMING_UP`: active for configurable `warmup_seconds` after boot or whenever a node reboot is detected via a drop in `uptime_ms` or `seq` (`FR-BE-05`).
   - Incomplete windows (`< 80%` expected `G` samples) can **never** produce `NORMAL` (`FR-FE-07`, `FR-DH-05`).
   - Auto-recover to normal operation when faults clear without restarting the backend; log fault start, end, and cause (`FR-DH-06`).

### 3.2 Feature Extraction, ML & Evaluation Integrity
- **Single Feature Codebase (`FR-FE-06`):** Live ingestion, `replay.py`, `train.py`, and `evaluate.py` must all import the exact same `src/aeroguard/ml/features.py`. Never duplicate feature math.
- **Clean-Air Baseline (`FR-FE-05`):** Update `clean_air_ref` **only** while status is `NORMAL`; freeze it in every other status.
- **Zero Data Leakage (`FR-ML-03`–`05`, `FR-FZ-05`, `FR-DR-07`):**
  - Lock 2 complete sessions as held-out test set before any model selection or parameter tuning.
  - Use `GroupKFold` grouped by `session_id` on training sessions.
  - Fit all preprocessing/scalers strictly inside a `scikit-learn` `Pipeline` on training folds only.
  - Re-fit fuzzy membership functions and fixed-threshold baseline parameters using pilot/training data only — **never** held-out sessions.
- **Reproducibility (`FR-ML-08`, `DR-05`):** Training must run from a single command with a fixed seed (`--seed 42`) and output a versioned model artefact + `model_card.json` (including CPU train/inference latency).

### 3.3 Fuzzy, Episodes, Muting & Explanations
- **Stateless Interference (`FR-DR-04`):** An `interference` prediction applies to the current window only; it must never suppress, delay, or lower a subsequent `ALERT` (`FT-13`).
- **Episode State Machine (`FR-DR-08`):** Starts on the first `ALERT` window and ends after **3 consecutive non-`ALERT` windows**. False-alarm metrics count episodes, not windows.
- **Mute Semantics (`FR-HR-02`–`04`, `FR-LI-03`):** 5-minute auto-expiring mute scoped to the current episode only. Silences **buzzer only** — never changes status, LED, dashboard visibility, or logging. A new episode after expiry must sound the buzzer again (`FT-11`, `FT-12`).
- **Faithful Explanations (`FR-EX-01`–`07`, `C6`):**
  - Deterministic templates only (no runtime LLM).
  - Every non-`NORMAL` status requires a plain-language explanation backed 100% by logged `feature_values`, `fired_rules` (ID + description), `predicted_class`, `fusion_cell`, `override_applied`, or `health_cause`.
  - No internal variable names (`g_raw`, `gas_dev_pct`, `aps_band`) in user-facing explanation text (`NFR-U-02`).
  - When the `>60% FS` override triggers, explicitly state the override and show the classifier prediction separately (`FR-EX-07`).

### 3.4 Storage, Config, Security & Replay Parity
- **Config-Driven (`NFR-M-06`, `DR-05`):** Put all tunable parameters (thresholds, window/hop, stale limits, mute duration, fuzzy MFs/rules, 3×3 fusion table) in `config/*.yaml`, never hard-coded. Compute a SHA-256 `rule_config_version` hash at startup and log it on every `event_log` row.
- **Append-Only Audit Log (`FR-HR-06`):** `audit_log` in SQLite (WAL mode) must enforce `BEFORE UPDATE` / `BEFORE DELETE` abort triggers.
- **Replay Parity (`FR-RP-01`–`04`):** `replay.py` must validate CSVs (reject missing columns/bad values clearly, `FT-15`), route rows through the exact same live pipeline at `1x` or `max` speed, and tag all outputs `source="replay"`.
- **Security (`NFR-S-01`–`07`):**
  - Require `X-Device-Key` on `POST /api/v1/telemetry` and login auth on dashboard endpoints.
  - Load all secrets from untracked `.env` only; never commit `.env`, keys, or passwords.
  - Bind backend to `127.0.0.1` or local LAN only.
  - Length-limit (≤ 280 chars) and HTML-escape free-text false-alarm notes.
  - Reject invalid payloads with HTTP 422, log & increment rejected counter, and never pass them to reasoning (`FR-BE-02`).

---

## 4. Hardware & Firmware Rules (`CMP-1`)

- **ADC Safety (`FR-SN-01`):** MQ-2 `AO` (0–5 V) must connect via a `10 kΩ` series / `15 kΩ` to-GND voltage divider ($\le 3.0\,\text{V}$). Always use an **ADC1** pin (`GPIO34`), never ADC2 (disabled when ESP32 Wi-Fi is active).
- **Sampling & Failure Reporting (`FR-SN-02`–`06`):** Non-blocking `millis()` timing: MQ-2 at `1 Hz`, DHT22 at `0.5 Hz`. If DHT22 fails, emit `t_c: null, h_rh: null, dht_ok: false` — never resend stale values.
- **Watchdog & Indicators (`FR-SN-07`–`10`, `FR-LI-01`–`03`):** Buzzer sounds **only** in `ALERT` when unmuted. If no backend status arrives for `10 s`, display "connection lost" LED pattern (never `NORMAL`) and auto-reconnect without manual reset.

---

## 5. Development, Testing & Verification Checklist

Before considering any task or PR complete:

1. **Run Tests:**
   - Unit tests: `pytest tests/unit/`
   - Regression tests (`S1`–`S5` fuzzy + `C6` explanation faithfulness): `pytest tests/regression/`
   - Fault & recovery suite (`FT-01`–`FT-17`): `pytest tests/fault/`
2. **Check Acceptance & Performance Constraints:**
   - Software latency `p95 <= 1.0 s` (`C4`, `NFR-P-01`), CPU-only laptop execution (`NFR-P-04`), no unbounded memory growth over 2-hour soak (`NFR-P-03`).
   - Colour + icon + text on all status banners (`NFR-U-01`).
   - Every dataset/model change updates `model_card.json`, `docs/dataset_log.md`, or `docs/data_sheet.md` (with UCI Gas Sensor Array Drift Dataset CC BY 4.0 citation where referenced, `DR-06`).
3. **Git & Responsible AI Hygiene (`NFR-M-03`–`05`, `RAI-10`):**
   - Work on feature branches with PRs; never commit `.env`, SQLite `.db` runtime files, or modified raw CSVs.
   - Update member contribution logs and include required AI-use disclosures in assessed documents.
