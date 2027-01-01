# AeroGuard — 10-Second Usability Test Protocol & Results Template (`NFR-U-03`)

| Field | Details |
| --- | --- |
| **Requirement** | `NFR-U-03`: A first-time user shall identify the current status and the reason for it within **10 seconds**, checked informally with **≥ 3 people outside the team**. |
| **Supporting Requirements** | `FR-UI-01`–`09`, `FR-UI-11`, `NFR-U-01` (colour + icon + text), `NFR-U-02` (plain-language explanations), `DR-04` (no personal names — Participant IDs only). |
| **Target Surface** | Vue.js (Vite) Dashboard (`frontend/`, `http://127.0.0.1:5173`) backed by local FastAPI (`http://127.0.0.1:8000`). |
| **Status** | Protocol ready; awaiting ≥ 3 external participant runs (kept open on Issue `#20` until completed). |

---

## 1. Test Setup (Facilitator Checklist)

1. Start the FastAPI backend (`.\.venv\Scripts\python.exe -m aeroguard.backend.app`) and Vue.js dashboard (`cd frontend; npm run dev`).
2. Sign in as `operator` on `http://127.0.0.1:5173` before the participant sits down (or test login separately if desired).
3. Prepare a stopwatch (phone timer) and **do not coach** the participant on AeroGuard terminology before the timed prompts — give only one sentence of context:
   > *"This is an experimental gas and smoke screening dashboard. I will show you four screens one at a time. For each screen, tell me the current status and why it is showing that status as quickly and accurately as you can."*
4. Record **Participant IDs only** (`P1`, `P2`, `P3`, …) — **never record names, emails, photos, or personal data** (`DR-04`).

---

## 2. Four Timed Test Scenarios (Reproducible via `--mock` or `multi_event_demo.csv`)

| Task | How Facilitator Triggers Screen | Exact Prompt Read to Participant | Expected Correct Answer |
| --- | --- | --- | --- |
| **T1 — `NORMAL`** | `python -m aeroguard.backend.serial_bridge --mock --scenario clean_air --skip-warmup` | *"Within 10 seconds: what is the current status, and is any action needed?"* | Status is **NORMAL** (clean air near baseline); no action required. |
| **T2 — `MONITORING`** | Switch to `--scenario steam --skip-warmup` (or replay `multi_event_demo.csv` during steam window) | *"Within 10 seconds: what is the status, and why is it showing that?"* | Status is **MONITORING**; probable harmless interference (humidity/steam rise with low gas deviation); system keeps watching. |
| **T3 — `ALERT` + Mute** | Switch to `--scenario gas --skip-warmup` (or `smoke_replay_sample.csv`); once in `ALERT`, ask participant to click **Mute Buzzer (5 min)** | *"Within 10 seconds: what is the status and reason? Then mute the buzzer and tell me whether the alert is still active."* | Status is **ALERT** (rapid/elevated gas response, possible gas/smoke event + fired rules); after muting, **only the buzzer is silent** while status/LED/logging stay active with countdown. |
| **T4 — `UNAVAILABLE`** | Stop `serial_bridge.py` (`>5 s` → `UNAVAILABLE`) **or** stop FastAPI backend (`Backend Unavailable` screen) | *"Within 10 seconds: can you trust the room is safe right now, and why?"* | **No** — sensor/backend is **UNAVAILABLE** / **Backend Unavailable** (connection lost; stale status hidden). |

**Additional Quick Check (`RAI-01` & `FR-UI-09`):** After T4, ask: *"Is this a certified life-safety alarm?"* (Expected: **No**, points to permanent yellow disclaimer banner) and, if replay was used, *"Was that live or replayed data?"* (Expected: **Replayed**, points to `● REPLAY MODE` badge).

---

## 3. Pass / Fail Criteria

- **Task Pass:** Participant states both the **correct status** and a **correct plain-language reason** in **`≤ 10.0 s`** without facilitator hints.
- **Requirement `NFR-U-03` Pass:** At least **3 non-team participants** (`P1`–`P3`) complete the protocol with median/typical comprehension time `≤ 10 s`, and any confusion over wording or layout is logged below for follow-up.

---

## 4. Timed Results Table (Fill During Testing — Participant IDs Only)

| Participant ID (No Names) | T1 `NORMAL` (s / Pass) | T2 `MONITORING` (s / Pass) | T3 `ALERT` + Mute (s / Pass) | T4 `UNAVAILABLE` (s / Pass) | `RAI-01` Disclaimer Noticed? | Overall Pass (`≤10 s`) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **P1** | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| **P2** | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |
| **P3** | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ | _TBD_ |

---

## 5. Post-Test Feedback & Action Items

| Participant ID | Confusing Term / Visual Element (if any) | Suggested UI Improvement | Action Taken / Issue Ref |
| --- | --- | --- | --- |
| **P1** | _TBD_ | _TBD_ | _TBD_ |
| **P2** | _TBD_ | _TBD_ | _TBD_ |
| **P3** | _TBD_ | _TBD_ | _TBD_ |
