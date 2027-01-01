# AeroGuard — Responsible AI, Ethics & Trustworthiness Package (`RAI-01` to `RAI-10`)

| Field | Details |
| --- | --- |
| **Project** | AeroGuard: An Explainable Multi-Sensor System for Gas and Smoke Event Screening |
| **Course** | SCSE3103 Cognitive Computing, Semester I 2026/2027 · Group DNF |
| **Authoritative Spec** | [`docs/requirement.md`](requirement.md) Section 7 (`RAI-01`–`RAI-10`), Section 5.5 (`DR-01`–`DR-06`), Section 6.3 (`NFR-S-01`–`NFR-S-07`) |
| **Module Lead** | Gan Rui En (A24CS0249) — Module 3 (Reasoning, Dashboard & Responsible AI) |

---

## 1. Purpose, Stakeholders & Accountability (`RAI-01`)

- **Intended Use:** Controlled bench experiments and classroom demonstrations testing whether hybrid temporal ML + Mamdani fuzzy inference + explicit rules reduces nuisance alerts vs. fixed thresholds without losing gas/smoke sensitivity.
- **Excluded Use:** Replacing or certifying against any life-safety gas/smoke alarm standard; calibrated gas concentration (`ppm`) measurement; autonomous emergency actuation (e.g., closing gas valves or notifying emergency services); unattended residential or industrial deployment.
- **Stakeholders & Accountability:** Operators (live monitoring, muting, false-alarm marking), Supervisors (history & audit review), Maintainers (diagnostics & YAML configs), Experimenters (data collection, replay, evaluation), and Assessors (course evidence). **The human operator remains solely accountable** for physical inspection and emergency response.
- **Verification:** Permanent non-alarm disclaimer banner (`FR-UI-08`) is rendered on every Vue.js view (`frontend/src/App.vue`, `frontend/src/components/LoginView.vue`) and documented in [`docs/user_guide.md`](user_guide.md).

---

## 2. Data Governance (`RAI-02`, `DR-01`–`DR-06`)

- **Source & Ownership:** Team-owned ambient multi-sensor telemetry (`G`, `T`, `H`) collected with our own ESP32 + MQ-2 + DHT22 hardware (`150–160` labelled trials across `≥ 8` sessions on `≥ 4` days, `FR-DC-05`). No human subjects are involved.
- **Minimisation & Privacy (`DR-04`):** Zero personal data (no names, images, audio, biometrics, or IP tracking). Human review actions in SQLite `audit_log` record **operator role only** (`operator`, `supervisor`, `maintainer`, `experimenter`, `system`).
- **Immutability & Traceability (`FR-DC-08`, `DR-05`):** Raw session CSVs in `data/raw/` are never edited manually; label corrections live separately in `data/labels/`. Every `event_log` row records `model_version` and the startup SHA-256 `rule_config_version` hash across `config/*.yaml`.
- **Storage, Access & Retention (`DR-01`–`DR-03`):** All runtime databases (`*.db`) and raw datasets remain local on the backend laptop (excluded from public Git commits via `.gitignore`); access is limited to Group DNF and the course lecturer, retained only through course assessment/appeals and deleted or archived as directed.
- **External Dataset Citation (`DR-06`):** The **UCI Gas Sensor Array Drift Dataset** (Vergara et al., 2012, licensed under **CC BY 4.0**) is referenced strictly as methodological background on metal-oxide sensor drift and is **never** used to train, tune, or validate AeroGuard models.

---

## 3. Fairness & Subgroup Evaluation (`RAI-03`)

- **Why Demographic Fairness Does Not Apply:** AeroGuard ingests exclusively ambient physical sensor telemetry (MQ-2 ADC counts, temperature, humidity) and collects zero data about people, demographics, or protected groups. Standard demographic parity metrics are therefore inapplicable.
- **Technical Subgroup Fairness Plan:** Instead of demographic slices, `src/aeroguard/ml/evaluate.py` reports performance disparities across operational conditions that can bias low-cost SnO₂ screening:
  1. **Interference sub-label:** `steam` vs. `ethanol` false-alarm rates (`C3`).
  2. **Session-to-session variation:** per-session recall and false alarms across days/ventilation setups.
  3. **Ambient humidity bands:** `< 60% RH`, `60–70% RH`, and `> 70% RH` (since water vapour shifts MQ-2 baseline conductivity).

---

## 4. Transparency & Explainability (`RAI-04`, `NFR-R-05`, `NFR-U-02`)

- **No Misleading Claims:** Classifier outputs are labelled **model scores** (never *"probability of danger"*); `G` is labelled raw ADC response (never calibrated `ppm`); `APS` (`0–100`) is labelled relative decision priority (never physical hazard severity).
- **100% Log-Backed Deterministic Explanations (`FR-EX-01`–`07`, `C6`):** `src/aeroguard/reasoning/explain.py` uses deterministic templates (no runtime LLM) grounded strictly in logged `FeatureWindow` directions, cautious class phrasing (*"possible"*, *"predicted"*), fired fuzzy rule IDs/descriptions from `config/fuzzy.yaml`, fusion cell or `> 60%` FS override notice (showing classifier prediction separately per `FR-EX-07`), and health causes.
- **Automated Verification:** `verify_explanation_faithfulness()` (`tests/regression/test_fuzzy_and_explain.py` and `tests/unit/test_module3_reasoning.py`) blocks forbidden internal/misleading terms (`g_raw`, `gas_dev_pct`, `aps_band`, `ppm`, `probability of danger`) and verifies 100% rule-ID and measurement-direction faithfulness.

---

## 5. Human Oversight (`RAI-05`, `FR-HR-01`–`08`)

- **Human-in-the-Loop Controls:** The Vue.js dashboard (`frontend/src/App.vue`) provides **Confirm Alert**, **Mute Buzzer (5 min)**, and **Mark False Alarm** (`≤ 280` chars) for active alert episodes.
- **Non-Bypassable Safety Guardrails:**
  - Muting silences **only the ESP32 buzzer** for `300 s` on the current episode; status banners, 4 Hz red LED, dashboard visibility, and logging remain active, and a new episode after expiry re-enables the buzzer (`FR-HR-02`–`04`, `FT-11`, `FT-12`).
  - Every action writes to SQLite `audit_log` protected by `BEFORE UPDATE` and `BEFORE DELETE` abort triggers (`FR-HR-06`).
  - User annotations **never** auto-retrain models or mutate thresholds/rules (`FR-HR-07`), and no UI control can disable detection or suppress future alerts (`FR-HR-08`, `NFR-S-07`).

---

## 6. Security, Privacy & Misuse Analysis (`RAI-06`, `NFR-S-01`–`07`)

| Threat / Misuse Scenario | Implemented Architectural Control | Verification |
| --- | --- | --- |
| **Muting abuse** (repeatedly silencing real hazards) | 5-minute auto-expiring episode-scoped mute; buzzer-only (4 Hz red LED & dashboard stay active); every mute logged to append-only `audit_log`. | `FT-11`, `FT-12` |
| **Sensor tampering / obstruction / unplug** | Unplug (`> 5 s` silent) → `UNAVAILABLE`; pinned ADC (`0`/`4095` ×5) or disconnected DHT22 (`> 10 s`) → `FAULT`; ESP32 `10 s` watchdog shows Magenta double-blink (never `NORMAL`). | `FT-02`–`05`, `FT-09` |
| **Unauthorized telemetry or UI access** | `X-Device-Key` required on `POST /api/v1/telemetry`; Bearer login required on all dashboard endpoints; secrets loaded exclusively from untracked `.env`; local `127.0.0.1`/LAN binding only. | `FT-07`, `FT-17`; Gate A7 (`#28`) adds token TTL, logout & login throttling |
| **Malformed input, XSS, or path traversal** | Strict Pydantic HTTP 422 validation (`FR-BE-02`); `≤ 280`-char note limit + Vue text escaping (zero `v-html`); replay filenames restricted strictly inside `data/samples/`. | `FT-06`, `FT-15`, `frontend/src/api.test.js` |
| **Unauthorized detection tampering** | `config/*.yaml` and `models/` are read-only at runtime (`NFR-S-07`) with SHA-256 `rule_config_version` stamped on every `event_log` row. | `test_config_loader_loads_yamls_and_hash` |

---

## 7. Reliability & Proxy Stimuli Disclosure (`RAI-07`, `NFR-R-01`–`04`)

- **Fail-Safe Architecture:** Backend boots in `UNAVAILABLE` (`FR-BE-10`); unhandled reasoning exceptions and missing ML models fail safe to `FAULT` (`NFR-R-01`, `FT-16`, `#30`); unmatched zero-rule fuzzy inputs route to `REVIEW_REQUIRED` (`#30`); incomplete windows never produce `NORMAL` (`FR-FE-07`); Vue.js hides stale status immediately on API loss (`FT-10`).
- **Fault Coverage:** All 17 fault/recovery cases (`FT-01`–`FT-17`) are automated in `tests/fault/` (software-verified; physical hardware fault demos & 2-hour soak scheduled in Sprint 3, `#18` / `#26`).
- **Proxy Stimuli Disclosure:** Physical experiments use small, ventilated, **non-ignition** proxies — warm-water steam, 70% ethanol mist, unignited butane, and approved incense smoke proxy (or replay-only smoke per `OI-07`). These are explicitly disclosed as **experimental proxies**, not real fire or industrial gas leaks.

---

## 8. Resource Awareness (`RAI-08`, `NFR-E-01`–`02`, `NFR-P-04`)

- **Zero External/Paid Runtime Dependencies:** Entire stack (ESP32 firmware, FastAPI, SQLite WAL, `scikit-learn`, `scikit-fuzzy`, Vue.js Vite) runs locally on a single laptop CPU with **no GPU** and **no cloud/LLM APIs**.
- **Logged Compute Footprint (`models/model_card_v0_synthetic.json` — placeholder PoC):**
  - Model: Random Forest (`150` trees, `max_depth=12`, `StandardScaler` pipeline, `2,880` synthetic windows).
  - CPU train time: `1.05 s`; CPU model inference latency: median `17.14 ms`, `p95 = 18.79 ms` (well within `C4` software `p95 ≤ 1.0 s`).
  - *Sprint 2/3 update:* Replace with final physical `models/model_card_v1.json` metrics and full end-to-end pipeline `p95` latency (`#14`, `#19`).

---

## 9. Residual Risks (`RAI-09`)

1. **Missed Hazard Events (False Negatives):** Low-concentration leaks, strong ventilation, or slow drifts below the `60%` FS override may be missed or delayed; AeroGuard is strictly supplementary.
2. **Ethanol vs. Gas Confusion:** A single MQ-2 sensor has overlapping sensitivity to ethanol vapour and butane (`S6` APS `84.9` ≈ `S3` APS `85.9`), which may still cause occasional false alarms or `REVIEW_REQUIRED` prompts.
3. **Sensor Drift & Aging:** SnO₂ baseline resistance shifts with warm-up duration, ambient humidity/temperature, and multi-day aging; `clean_air_ref` EMA mitigates slow drift in `NORMAL` only.
4. **Power / USB Disconnection:** Losing laptop power or USB connection stops screening; mitigated via `5 s` backend `UNAVAILABLE`, `10 s` ESP32 watchdog LED, and immediate `Backend Unavailable` UI state.

---

## 10. Generative AI Use Disclosure Template (`RAI-10`)

Every assessed document (Design PDF, Evaluation Report, Final Report) must include an up-to-date disclosure table following SCSE3103 Project Instruction Section 8:

| Disclosure Field | Entry (Update per Deliverable) |
| --- | --- |
| **AI Tools Used** | _e.g., Google Antigravity (Gemini), OpenAI ChatGPT (Codex)_ |
| **Purpose of Use** | _e.g., Code scaffolding, test generation, documentation drafting & cross-checking against `requirement.md`_ |
| **Material Generated / Transformed** | _List specific files, diagrams, or report sections assisted by AI_ |
| **Verification Performed by Team** | _e.g., Reviewed all code/docs against repo files; ran `pytest` (52/52 passing), `npm test` (7/7), `npm run build`; verified citations & test logs_ |
| **Responsible Member(s)** | _Name & Matric No. (all three Group DNF members jointly accept accountability)_ |

---

## References

- Vergara, A., Vembu, S., Ayhan, T., Ryan, M. A., Homer, M. L., & Huerta, R. (2012). Chemical gas sensor drift compensation using classifier ensembles [UCI Gas Sensor Array Drift Dataset, CC BY 4.0]. *Sensors and Actuators B: Chemical*, 166–167, 320–329. https://doi.org/10.1016/j.snb.2012.01.074
