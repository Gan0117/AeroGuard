"""Deterministic synthetic multi-session CSV generator for v0-synthetic bootstrap (hardware-free dev)."""

from __future__ import annotations

import argparse
import csv
import math
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aeroguard.ml.record import CSV_COLUMNS


def _simulate_trial(
    *,
    rng: random.Random,
    base_g: float,
    base_t: float,
    base_h: float,
    label: str,
    sub_label: str,
    duration_s: int,
) -> list[tuple[int, float, float, bool]]:
    """Simulate 1 Hz (g_raw, t_c, h_rh, stimulus_onset) points for one trial."""
    rows: list[tuple[int, float, float, bool]] = []
    g = base_g
    t = base_t
    h = base_h

    # Per-trial randomized magnitudes
    steam_dh = rng.uniform(12.0, 24.0)
    steam_dg = rng.uniform(90.0, 220.0)
    eth_dg = rng.uniform(550.0, 1050.0)
    gas_dg = rng.uniform(1200.0, 2300.0)
    smoke_dg = rng.uniform(900.0, 1750.0)
    smoke_dt = rng.uniform(1.6, 3.6)

    onset_idx = 2
    for s in range(duration_s):
        onset = s == onset_idx
        active = s >= onset_idx
        tau = max(0, s - onset_idx)

        target_g = base_g
        target_t = base_t
        target_h = base_h

        if active:
            if label == "interference" and sub_label == "steam":
                target_g = base_g + steam_dg * (1.0 - math.exp(-tau / 4.0))
                target_h = min(98.0, base_h + steam_dh * (1.0 - math.exp(-tau / 3.0)))
                target_t = base_t + 0.15 * (1.0 - math.exp(-tau / 6.0))
            elif label == "interference" and sub_label == "ethanol":
                # Brief ethanol mist: rapid spike then decays over ~12s
                pulse = math.exp(-tau / 7.0) * (1.0 - math.exp(-tau / 1.5)) * 2.2
                target_g = base_g + eth_dg * pulse
                target_h = min(95.0, base_h + rng.uniform(1.0, 3.5) * pulse)
            elif label == "gas":
                # Sustained unignited butane release: sharp rise, steady T & H
                target_g = base_g + gas_dg * (1.0 - math.exp(-tau / 2.5))
            elif label == "smoke":
                # Incense smoke proxy: sustained G rise + rising temperature
                target_g = base_g + smoke_dg * (1.0 - math.exp(-tau / 4.5))
                target_t = base_t + smoke_dt * (1.0 - math.exp(-tau / 8.0))
                target_h = max(25.0, base_h - 1.5 * (1.0 - math.exp(-tau / 8.0)))

        g += (target_g - g) * 0.55 + rng.uniform(-7.0, 7.0)
        t += (target_t - t) * 0.35 + rng.uniform(-0.04, 0.04)
        h += (target_h - h) * 0.45 + rng.uniform(-0.20, 0.20)

        rows.append(
            (
                max(0, min(4095, int(round(g)))),
                round(max(-40.0, min(80.0, t)), 2),
                round(max(0.0, min(100.0, h)), 2),
                onset,
            )
        )
    return rows


def _write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def generate_synthetic_sessions(out_dir: Path, seed: int = 42) -> list[Path]:
    """Generate 8 balanced synthetic sessions (160 trials total) for v0-synthetic training & eval."""
    rng = random.Random(seed)
    base_time = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)

    # Ambient conditions varied across 8 sessions (including <60%, 60-70%, >70% RH buckets)
    session_profiles = [
        ("SYN_S01", 390.0, 25.2, 54.0),
        ("SYN_S02", 425.0, 26.8, 63.0),
        ("SYN_S03", 455.0, 28.4, 72.5),
        ("SYN_S04", 410.0, 24.5, 57.0),
        ("SYN_S05", 470.0, 27.9, 68.0),
        ("SYN_S06", 440.0, 29.1, 74.0),
        ("SYN_S07", 405.0, 25.8, 56.0),  # Held-out session candidate (low RH)
        ("SYN_S08", 460.0, 28.2, 73.0),  # Held-out session candidate (high RH)
    ]

    created: list[Path] = []
    for s_idx, (session_id, base_g, base_t, base_h) in enumerate(session_profiles):
        t_cur = base_time + timedelta(hours=12 * s_idx)
        seq = 0
        uptime_ms = 0
        rows: list[dict] = []

        def _append_row(
            *,
            trial_id: str,
            g_raw: int,
            t_c: float,
            h_rh: float,
            label: str,
            sub_label: str,
            onset: bool,
        ) -> None:
            nonlocal t_cur, seq, uptime_ms
            rows.append(
                {
                    "received_at_utc": t_cur.isoformat(),
                    "session_id": session_id,
                    "trial_id": trial_id,
                    "device_id": "esp32-synth-01",
                    "seq": seq,
                    "uptime_ms": uptime_ms,
                    "g_raw": g_raw,
                    "t_c": t_c,
                    "h_rh": h_rh,
                    "dht_ok": True,
                    "label": label,
                    "sub_label": sub_label,
                    "stimulus_onset": onset,
                }
            )
            t_cur += timedelta(seconds=1)
            seq += 1
            uptime_ms += 1000

        # 15s warmup block
        for _ in range(15):
            _append_row(
                trial_id="",
                g_raw=int(round(base_g + rng.uniform(20, 60))),
                t_c=round(base_t + rng.uniform(-0.1, 0.1), 2),
                h_rh=round(base_h + rng.uniform(-0.3, 0.3), 2),
                label="warmup",
                sub_label="",
                onset=False,
            )

        # 15s initial clean-air recovery to seed clean_air_ref
        for _ in range(15):
            _append_row(
                trial_id="",
                g_raw=int(round(base_g + rng.uniform(-6, 6))),
                t_c=round(base_t + rng.uniform(-0.05, 0.05), 2),
                h_rh=round(base_h + rng.uniform(-0.2, 0.2), 2),
                label="recovery",
                sub_label="",
                onset=False,
            )

        # 20 balanced trials per session: 5 normal, 5 interference (2-3 steam/ethanol), 5 gas, 5 smoke
        steam_count = 3 if s_idx % 2 == 0 else 2
        ethanol_count = 5 - steam_count
        trial_specs = (
            [("normal", "")] * 5
            + [("interference", "steam")] * steam_count
            + [("interference", "ethanol")] * ethanol_count
            + [("gas", "")] * 5
            + [("smoke", "")] * 5
        )
        rng.shuffle(trial_specs)

        for t_num, (lbl, sub) in enumerate(trial_specs, start=1):
            trial_id = f"T{t_num:03d}"
            sim = _simulate_trial(
                rng=rng,
                base_g=base_g,
                base_t=base_t,
                base_h=base_h,
                label=lbl,
                sub_label=sub,
                duration_s=24,
            )
            for g_raw, t_c, h_rh, onset in sim:
                _append_row(
                    trial_id=trial_id,
                    g_raw=g_raw,
                    t_c=t_c,
                    h_rh=h_rh,
                    label=lbl,
                    sub_label=sub,
                    onset=onset,
                )
            # 12s clean-air recovery between trials so sliding windows don't leak across trials
            for _ in range(12):
                _append_row(
                    trial_id="",
                    g_raw=int(round(base_g + rng.uniform(-6, 6))),
                    t_c=round(base_t + rng.uniform(-0.05, 0.05), 2),
                    h_rh=round(base_h + rng.uniform(-0.2, 0.2), 2),
                    label="recovery",
                    sub_label="",
                    onset=False,
                )

        out_path = Path(out_dir) / f"{session_id}.csv"
        _write_csv(out_path, rows)
        created.append(out_path)
    return created


def generate_sample_replays(samples_dir: Path, seed: int = 42) -> list[Path]:
    """Create curated replay CSVs in data/samples/ for hardware-free demonstrations (DS-06)."""
    rng = random.Random(seed + 100)
    base_time = datetime(2026, 12, 15, 10, 0, 0, tzinfo=timezone.utc)
    base_g, base_t, base_h = 420.0, 27.0, 62.0

    def _build_sequence(session_id: str, blocks: list[tuple[str, str, str, int]]) -> list[dict]:
        t_cur = base_time
        seq = 0
        uptime_ms = 65_000  # Start past warm-up so 1x classroom replay shows operational decisions promptly
        rows: list[dict] = []
        for trial_id, lbl, sub, dur in blocks:
            if lbl in ("normal", "recovery"):
                for _ in range(dur):
                    rows.append(
                        {
                            "received_at_utc": t_cur.isoformat(),
                            "session_id": session_id,
                            "trial_id": trial_id,
                            "device_id": "esp32-sample-01",
                            "seq": seq,
                            "uptime_ms": uptime_ms,
                            "g_raw": int(round(base_g + rng.uniform(-6, 6))),
                            "t_c": round(base_t + rng.uniform(-0.04, 0.04), 2),
                            "h_rh": round(base_h + rng.uniform(-0.2, 0.2), 2),
                            "dht_ok": True,
                            "label": lbl,
                            "sub_label": "",
                            "stimulus_onset": False,
                        }
                    )
                    t_cur += timedelta(seconds=1)
                    seq += 1
                    uptime_ms += 1000
            else:
                sim = _simulate_trial(
                    rng=rng,
                    base_g=base_g,
                    base_t=base_t,
                    base_h=base_h,
                    label=lbl,
                    sub_label=sub,
                    duration_s=dur,
                )
                for g_raw, t_c, h_rh, onset in sim:
                    rows.append(
                        {
                            "received_at_utc": t_cur.isoformat(),
                            "session_id": session_id,
                            "trial_id": trial_id,
                            "device_id": "esp32-sample-01",
                            "seq": seq,
                            "uptime_ms": uptime_ms,
                            "g_raw": g_raw,
                            "t_c": t_c,
                            "h_rh": h_rh,
                            "dht_ok": True,
                            "label": lbl,
                            "sub_label": sub,
                            "stimulus_onset": onset,
                        }
                    )
                    t_cur += timedelta(seconds=1)
                    seq += 1
                    uptime_ms += 1000
        return rows

    smoke_path = Path(samples_dir) / "smoke_replay_sample.csv"
    _write_csv(
        smoke_path,
        _build_sequence(
            "SAMPLE_SMOKE_DS06",
            [
                ("T001", "normal", "", 15),
                ("T002", "smoke", "", 25),
                ("", "recovery", "", 15),
            ],
        ),
    )

    multi_path = Path(samples_dir) / "multi_event_demo.csv"
    _write_csv(
        multi_path,
        _build_sequence(
            "SAMPLE_MULTI_DEMO",
            [
                ("T001", "normal", "", 15),
                ("T002", "interference", "steam", 20),
                ("", "recovery", "", 15),
                ("T003", "interference", "ethanol", 20),
                ("", "recovery", "", 15),
                ("T004", "gas", "", 25),
                ("", "recovery", "", 15),
            ],
        ),
    )
    return [smoke_path, multi_path]


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate synthetic AeroGuard sessions & sample CSVs")
    parser.add_argument("--out-dir", type=Path, default=Path("data/synthetic"))
    parser.add_argument("--samples-dir", type=Path, default=Path("data/samples"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--write-samples", action="store_true", help="Also write curated demo CSVs to data/samples/")
    args = parser.parse_args()

    paths = generate_synthetic_sessions(args.out_dir, seed=args.seed)
    print(f"Generated {len(paths)} synthetic sessions in {args.out_dir}")
    if args.write_samples:
        sample_paths = generate_sample_replays(args.samples_dir, seed=args.seed)
        print(f"Generated {len(sample_paths)} sample replay CSVs in {args.samples_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
