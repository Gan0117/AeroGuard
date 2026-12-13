# AeroGuard — Dataset Log

Records all physical data-collection sessions (`FR-DC-05`, `FR-DC-06`, `FR-DC-08`).

- **Target:** 150–160 balanced sequences across `normal`, `interference` (`steam` / `ethanol`), `gas`, and `smoke`, from **≥ 8 sessions** on **≥ 4 days**.
- **Immutability rule (`FR-DC-08`):** Never edit raw CSV files in `data/raw/`. Record any label corrections in `data/labels/` and note them below.
- **Held-out split (`FR-ML-04`):** Lock **2 complete sessions** before model selection or fuzzy tuning.

---

## Session Summary Table

| Session ID | Date | Location | Ventilation | Normal | Steam | Ethanol | Gas | Smoke | Split (`train`/`held-out`/`pilot`) | Anomalies / Notes |
| --- | --- | --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| *(paste row printed by `record.py` here)* | | | | | | | | | | |

---

## Label Corrections Log (`data/labels/`)

| Date | Session ID | Trial ID | Correction File | Reason |
| --- | --- | --- | --- | --- |
| *(none yet)* | | | | |
