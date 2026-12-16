"""AeroGuard Operator & Experimenter Streamlit Dashboard (CMP-4, FR-UI-01 to FR-UI-12)."""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any, Optional

import httpx
import pandas as pd

try:
    import streamlit as st
except ModuleNotFoundError:  # pragma: no cover — allows unit-testing DashboardApiClient without Streamlit
    st = None  # type: ignore[assignment]

DISCLAIMER_TEXT = (
    "PROTOTYPE DISCLAIMER (RAI-01): AeroGuard is a supplementary screening prototype for controlled "
    "experiments and classroom demonstration. It is NOT a certified life-safety gas or smoke alarm, "
    "does not measure calibrated gas concentrations (ppm), and performs no autonomous emergency action."
)

STATUS_STYLES: dict[str, tuple[str, str, str]] = {
    "NORMAL": ("#16a34a", "✅", "NORMAL"),
    "MONITORING": ("#ca8a04", "👁️", "MONITORING"),
    "REVIEW_REQUIRED": ("#ea580c", "⚠️", "REVIEW REQUIRED"),
    "ALERT": ("#dc2626", "🚨", "ALERT"),
    "WARMING_UP": ("#2563eb", "🔥", "WARMING UP"),
    "FAULT": ("#9333ea", "🔧", "FAULT"),
    "UNAVAILABLE": ("#4b5563", "🔌", "UNAVAILABLE"),
}


class DashboardApiClient:
    """Thin HTTP client decoupling UI logic from FastAPI and handling Backend Unavailable safely (FT-10)."""

    def __init__(self, base_url: str, token: Optional[str] = None, timeout: float = 2.5) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {"Authorization": f"Bearer {self.token}"}

    def login(self, username: str, password: str) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/api/v1/auth/login",
                json={"username": username, "password": password},
            )
            resp.raise_for_status()
            data = resp.json()
            self.token = data["access_token"]
            return data

    def get_status(self) -> dict[str, Any]:
        """Fetch live status; returns backend_available=False immediately on any transport/server failure."""
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{self.base_url}/api/v1/status", headers=self._headers())
                if resp.status_code == 401:
                    return {"backend_available": True, "auth_expired": True, "data": None}
                resp.raise_for_status()
                return {"backend_available": True, "auth_expired": False, "data": resp.json()}
        except httpx.HTTPError as exc:
            return {"backend_available": False, "auth_expired": False, "data": None, "error": str(exc)}

    def get_readings(self, minutes: int = 5) -> list[dict[str, Any]]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(
                f"{self.base_url}/api/v1/readings",
                params={"minutes": minutes},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json().get("readings", [])

    def get_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(
                f"{self.base_url}/api/v1/events",
                params={"limit": limit},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json().get("events", [])

    def get_health(self) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(f"{self.base_url}/api/v1/health", headers=self._headers())
            resp.raise_for_status()
            return resp.json()

    def confirm_episode(self, episode_id: str) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/api/v1/episodes/{episode_id}/confirm",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()

    def mute_episode(self, episode_id: str) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/api/v1/episodes/{episode_id}/mute",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()

    def mark_false_alarm(self, episode_id: str, note: str) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/api/v1/episodes/{episode_id}/false-alarm",
                json={"note": note[:280]},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()

    def start_replay(self, filename: str, speed: str = "1x") -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(
                f"{self.base_url}/api/v1/replay/start",
                json={"filename": filename, "speed": speed},
                headers=self._headers(),
            )
            resp.raise_for_status()
            return resp.json()

    def stop_replay(self) -> dict[str, Any]:
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(f"{self.base_url}/api/v1/replay/stop", headers=self._headers())
            resp.raise_for_status()
            return resp.json()


def _render_status_banner(status_name: str, episode_id: Optional[str]) -> None:
    color, icon, label = STATUS_STYLES.get(status_name, ("#4b5563", "❓", status_name))
    ep_html = f" &nbsp;|&nbsp; Active Episode: <code>{html.escape(episode_id)}</code>" if episode_id else ""
    st.markdown(
        f"""
        <div style="padding:1rem 1.25rem;border-radius:10px;background-color:{color};color:white;margin-bottom:0.75rem;">
            <div style="font-size:1.5rem;font-weight:700;">{icon} STATUS: {html.escape(label)}{ep_html}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_live_panel(client: DashboardApiClient) -> None:
    res = client.get_status()
    if not res["backend_available"]:
        st.error(
            "⛔ **Backend Unavailable** — Cannot reach the AeroGuard backend API. "
            "No stale status is shown; verify the backend server is running."
        )
        return

    if res.get("auth_expired"):
        st.warning("Session expired. Please log in again.")
        st.session_state["token"] = None
        return

    data = res["data"]
    if data.get("source") == "replay":
        st.warning(
            "📼 **REPLAY MODE ACTIVE** — Displaying recorded CSV replay data (`source='replay'`), "
            "not live sensor telemetry."
        )

    status_name = data["status"]
    episode_id = data.get("episode_id")
    _render_status_banner(status_name, episode_id)

    st.info(f"**Explanation:** {html.escape(data['explanation_text'])}")

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Predicted Class", data.get("predicted_class") or "—")
    aps_val = data.get("aps")
    aps_band = data.get("aps_band")
    c2.metric("Alert Priority Score (APS)", f"{aps_val:.1f} ({aps_band})" if aps_val is not None else "—")
    c3.metric("Raw Gas Reading (G)", data.get("latest_g_raw") if data.get("latest_g_raw") is not None else "—")
    t_val = data.get("latest_t_c")
    c4.metric("Temperature", f"{t_val:.1f} °C" if t_val is not None else "—")
    h_val = data.get("latest_h_rh")
    c5.metric("Humidity", f"{h_val:.1f} %RH" if h_val is not None else "—")

    if data.get("muted"):
        st.warning(
            f"🔇 **Buzzer Muted** ({data.get('mute_remaining_s', 0)} s remaining). "
            "Visual status, LED, and event logging remain active."
        )

    col_left, col_right = st.columns(2)
    with col_left:
        st.subheader("Model Scores & Fired Fuzzy Rules")
        st.caption("Model scores are relative classifier outputs — never a calibrated concentration or probability of danger.")
        scores = data.get("model_scores") or {}
        if scores:
            score_df = pd.DataFrame(
                [{"Class": k, "Model Score": v} for k, v in scores.items()]
            ).set_index("Class")
            st.bar_chart(score_df)
        else:
            st.caption("No classifier scores for the current state.")

        fired = data.get("fired_rules") or {}
        if fired:
            rules_df = pd.DataFrame(
                [{"Rule ID": k, "Firing Strength": v} for k, v in sorted(fired.items())]
            )
            st.dataframe(rules_df, use_container_width=True, hide_index=True)

    with col_right:
        st.subheader("Device Health & Human Oversight")
        health = data.get("health", {})
        st.write(
            f"- **Health State:** `{health.get('status', 'UNKNOWN')}`\n"
            f"- **Last Message (UTC):** `{data.get('last_message_utc') or 'Never'}`\n"
            f"- **Seconds Since Last Message:** `{health.get('seconds_since_last_msg', 0.0):.1f} s`\n"
            f"- **Warm-up Remaining:** `{health.get('warmup_remaining_s', 0)} s`"
        )
        if health.get("cause"):
            st.caption(f"Health detail: {health['cause']}")

        if episode_id:
            st.markdown(f"**Active Episode Controls (`{episode_id}`)**")
            b1, b2 = st.columns(2)
            if b1.button("✅ Confirm Alert", key=f"confirm_{episode_id}"):
                client.confirm_episode(episode_id)
                st.success("Alert confirmed and logged.")
            if b2.button("🔇 Mute Buzzer (5 min)", key=f"mute_{episode_id}"):
                client.mute_episode(episode_id)
                st.success("Buzzer muted for 5 minutes (current episode only).")

            with st.form(key=f"fa_form_{episode_id}"):
                fa_note = st.text_input("False-alarm note (max 280 chars)", max_chars=280)
                if st.form_submit_button("🚩 Mark Suspected False Alarm"):
                    client.mark_false_alarm(episode_id, fa_note)
                    st.success("Marked as suspected false alarm in audit log.")
        else:
            st.caption("No active ALERT episode requiring operator review.")

    st.subheader("5-Minute Sensor Trends (Raw G, Temperature, Humidity)")
    try:
        readings = client.get_readings(minutes=5)
        if readings:
            rdf = pd.DataFrame(readings)
            rdf["time"] = pd.to_datetime(rdf["received_at_utc"])
            rdf = rdf.set_index("time")
            tc1, tc2 = st.columns(2)
            tc1.line_chart(rdf[["g_raw"]].rename(columns={"g_raw": "MQ-2 Raw ADC (G)"}))
            tc2.line_chart(rdf[["t_c", "h_rh"]].rename(columns={"t_c": "Temp (°C)", "h_rh": "Humidity (%RH)"}))
        else:
            st.caption("No readings recorded in the last 5 minutes yet.")
    except httpx.HTTPError:
        st.error("⛔ Backend Unavailable while loading recent readings.")


def _render_history_tab(client: DashboardApiClient) -> None:
    st.subheader("Event & Review History")
    try:
        events = client.get_events(limit=100)
        health = client.get_health()
        st.caption(
            f"Backend uptime: {health['uptime_s']:.0f}s | Accepted: {health['accepted_count']} | "
            f"Rejected: {health['rejected_count']} | Duplicates: {health['duplicate_count']} | "
            f"Config hash: `{health['rule_config_version']}`"
        )
        if events:
            rows = [
                {
                    "Time (UTC)": e["time_utc"],
                    "Source": e["source"],
                    "Transition": f"{e['previous_status']} -> {e['new_status']}",
                    "Episode": e.get("episode_id") or "-",
                    "Class": e.get("predicted_class") or "-",
                    "APS": e.get("aps") if e.get("aps") is not None else "-",
                    "Confirmed": bool(e.get("confirmed_at_utc")),
                    "False Alarm": bool(e.get("marked_false_alarm")),
                    "False Alarm Note": html.escape(e.get("false_alarm_note") or ""),
                    "Explanation": e["explanation_text"],
                }
                for e in events
            ]
            st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)
        else:
            st.info("No status transitions logged yet.")
    except httpx.HTTPError:
        st.error("⛔ Backend Unavailable while loading event history.")


def _render_replay_tab(client: DashboardApiClient) -> None:
    st.subheader("Replay Demonstration Panel (DS-06)")
    st.caption(
        "Streams a validated sample CSV from `data/samples/` through the exact live ingestion, "
        "health, feature, and reasoning pipeline tagged with `source='replay'`."
    )
    samples_dir = Path("data/samples")
    sample_files = sorted(p.name for p in samples_dir.glob("*.csv")) if samples_dir.exists() else []
    if not sample_files:
        st.warning("No sample CSV files found in `data/samples/`.")
        return

    chosen = st.selectbox("Select sample recording", sample_files)
    speed = st.radio("Replay speed", ["1x", "max"], horizontal=True)
    col_start, col_stop = st.columns(2)
    if col_start.button("▶️ Start Replay"):
        try:
            resp = client.start_replay(chosen, speed=speed)
            st.success(resp.get("message", "Replay started."))
        except httpx.HTTPError as exc:
            st.error(f"Could not start replay: {exc}")
    if col_stop.button("⏹️ Stop Replay"):
        try:
            resp = client.stop_replay()
            st.info(resp.get("message", "Replay stopped."))
        except httpx.HTTPError as exc:
            st.error(f"Could not stop replay: {exc}")


def run_dashboard() -> None:  # pragma: no cover
    st.set_page_config(page_title="AeroGuard Screening Monitor", page_icon="🛡️", layout="wide")
    st.title("🛡️ AeroGuard — Explainable Multi-Sensor Screening Prototype")
    st.warning(DISCLAIMER_TEXT)

    default_url = os.getenv("AEROGUARD_BACKEND_URL", "http://127.0.0.1:8000")
    if "backend_url" not in st.session_state:
        st.session_state["backend_url"] = default_url
    if "token" not in st.session_state:
        st.session_state["token"] = None
    if "role" not in st.session_state:
        st.session_state["role"] = None

    with st.sidebar:
        st.header("Connection")
        backend_url = st.text_input("Backend URL", value=st.session_state["backend_url"])
        st.session_state["backend_url"] = backend_url
        auto_refresh = st.checkbox("Auto-refresh (1 s)", value=True)
        if st.session_state["token"] and st.button("Log out"):
            st.session_state["token"] = None
            st.session_state["role"] = None
            st.rerun()

    client = DashboardApiClient(st.session_state["backend_url"], token=st.session_state["token"])

    if not st.session_state["token"]:
        st.subheader("Operator Login")
        with st.form("login_form"):
            username = st.text_input("Role / Username", value="operator")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Sign In")
            if submitted:
                try:
                    auth_data = client.login(username, password)
                    st.session_state["token"] = auth_data["access_token"]
                    st.session_state["role"] = auth_data["operator_role"]
                    st.rerun()
                except httpx.HTTPError as exc:
                    st.error(f"Login failed (backend unreachable or invalid credentials): {exc}")
        return

    tab_live, tab_history, tab_replay = st.tabs(["Live Monitor", "Event History", "Replay Demo"])
    with tab_live:
        if auto_refresh:
            @st.fragment(run_every=1)
            def _live_fragment() -> None:
                _render_live_panel(client)

            _live_fragment()
        else:
            if st.button("Refresh Now"):
                st.rerun()
            _render_live_panel(client)

    with tab_history:
        _render_history_tab(client)

    with tab_replay:
        _render_replay_tab(client)


if __name__ == "__main__" and st is not None:  # pragma: no cover
    run_dashboard()
