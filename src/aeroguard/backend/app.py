"""FastAPI REST API for AeroGuard backend (CMP-2, Section 5.1)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from aeroguard.backend.auth import AuthManager
from aeroguard.backend.config_loader import (
    AppConfig,
    load_app_config,
    load_runtime_secrets,
)
from aeroguard.backend.health import DeviceHealthMonitor
from aeroguard.backend.pipeline_runner import PipelineRunner, ReasoningHook
from aeroguard.backend.replay import ReplayRunner, ReplayValidationError
from aeroguard.backend.storage import AeroGuardStorage
from aeroguard.reasoning.decision import LiveCognitivePipeline
from aeroguard.schemas import (
    FalseAlarmRequest,
    HealthResponse,
    LoginRequest,
    LoginResponse,
    ReplayControlResponse,
    ReplayStartRequest,
    SourceType,
    StatusResponse,
    TelemetryAck,
    TelemetryMessage,
)

logger = logging.getLogger(__name__)


@dataclass
class BackendContext:
    app_config: AppConfig
    storage: AeroGuardStorage
    health: DeviceHealthMonitor
    runner: PipelineRunner
    replay: ReplayRunner
    auth: AuthManager
    samples_dir: Path
    clock: Callable[[], datetime]


def create_app(
    *,
    app_config: Optional[AppConfig] = None,
    config_dir: Path = Path("config"),
    db_path: Optional[Path] = None,
    device_key: Optional[str] = None,
    dashboard_user: Optional[str] = None,
    dashboard_password: Optional[str] = None,
    clock: Optional[Callable[[], datetime]] = None,
    reasoning_fn: Optional[ReasoningHook] = None,
    enable_cognitive: bool = False,
    model_path: Optional[Path] = Path("models/model_v0_synthetic.joblib"),
    samples_dir: Path = Path("data/samples"),
) -> FastAPI:
    """Build and configure the AeroGuard FastAPI application."""
    cfg = app_config or load_app_config(config_dir)
    utc_clock = clock or (lambda: datetime.now(timezone.utc))

    if device_key is None or dashboard_password is None or db_path is None or dashboard_user is None:
        secrets = load_runtime_secrets()
        resolved_db = db_path or secrets.db_path
        resolved_device_key = device_key if device_key is not None else secrets.device_key
        resolved_user = dashboard_user if dashboard_user is not None else secrets.dashboard_user
        resolved_pass = (
            dashboard_password if dashboard_password is not None else secrets.dashboard_password
        )
    else:
        resolved_db = db_path
        resolved_device_key = device_key
        resolved_user = dashboard_user
        resolved_pass = dashboard_password

    storage = AeroGuardStorage(resolved_db)
    health = DeviceHealthMonitor(cfg.system.device_health, clock=utc_clock)
    resolved_reasoning = reasoning_fn
    if resolved_reasoning is None and enable_cognitive:
        resolved_reasoning = LiveCognitivePipeline(cfg, model_path=model_path)

    runner = PipelineRunner(
        app_config=cfg,
        storage=storage,
        health=health,
        reasoning_fn=resolved_reasoning,
        clock=utc_clock,
    )
    replay_runner = ReplayRunner(runner)
    auth = AuthManager(
        device_key=resolved_device_key,
        dashboard_user=resolved_user,
        dashboard_password=resolved_pass,
    )

    ctx = BackendContext(
        app_config=cfg,
        storage=storage,
        health=health,
        runner=runner,
        replay=replay_runner,
        auth=auth,
        samples_dir=Path(samples_dir),
        clock=utc_clock,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        yield
        ctx.replay.stop()
        ctx.storage.close()

    app = FastAPI(
        title="AeroGuard Backend API",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.state.ctx = ctx

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        if request.url.path == "/api/v1/telemetry":
            ctx.health.increment_rejected()
            logger.warning("Rejected invalid telemetry payload: %s", exc.errors())
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})

    def require_device_key(x_device_key: Optional[str] = Header(default=None)) -> None:
        if not ctx.auth.verify_device_key(x_device_key):
            ctx.health.increment_rejected()
            raise HTTPException(status_code=401, detail="Invalid or missing X-Device-Key")

    def _extract_bearer(authorization: Optional[str]) -> Optional[str]:
        if not authorization:
            return None
        prefix = "Bearer "
        if authorization.startswith(prefix):
            return authorization[len(prefix) :].strip()
        return None

    def require_dashboard_auth(authorization: Optional[str] = Header(default=None)) -> str:
        token = _extract_bearer(authorization)
        role = ctx.auth.verify_token(token)
        if role is None:
            raise HTTPException(status_code=401, detail="Authentication required")
        return role

    def require_status_auth(
        authorization: Optional[str] = Header(default=None),
        x_device_key: Optional[str] = Header(default=None),
    ) -> str:
        role = ctx.auth.verify_token(_extract_bearer(authorization))
        if role is not None:
            return role
        if ctx.auth.verify_device_key(x_device_key):
            return "device"
        raise HTTPException(status_code=401, detail="Authentication required")

    @app.post("/api/v1/telemetry", response_model=TelemetryAck)
    def ingest_telemetry(
        msg: TelemetryMessage,
        source: SourceType = Query(default="live"),
        session_id: Optional[str] = Query(default=None),
        _: None = Depends(require_device_key),
    ) -> TelemetryAck:
        return ctx.runner.process_telemetry(msg, source=source, session_id=session_id)

    @app.post("/api/v1/auth/login", response_model=LoginResponse)
    def login(payload: LoginRequest) -> LoginResponse:
        result = ctx.auth.authenticate(payload.username, payload.password)
        if result is None:
            raise HTTPException(status_code=401, detail="Invalid credentials")
        token, role = result
        ctx.storage.append_audit(
            time_utc=ctx.clock(),
            action="login",
            operator_role=role,
            episode_id=None,
            note="Dashboard login succeeded.",
        )
        return LoginResponse(access_token=token, operator_role=role)

    @app.get("/api/v1/status", response_model=StatusResponse)
    def get_status(_: str = Depends(require_status_auth)) -> StatusResponse:
        return ctx.runner.poll_status()

    @app.get("/api/v1/readings")
    def get_readings(
        minutes: int = Query(default=5, ge=1, le=120),
        _: str = Depends(require_dashboard_auth),
    ) -> dict:
        rows = ctx.storage.get_recent_telemetry(minutes=minutes, now=ctx.clock())
        return {"minutes": minutes, "count": len(rows), "readings": rows}

    @app.get("/api/v1/events")
    def get_events(
        limit: int = Query(default=100, ge=1, le=500),
        _: str = Depends(require_dashboard_auth),
    ) -> dict:
        events = ctx.storage.get_events(limit=limit)
        return {"count": len(events), "events": events}

    @app.get("/api/v1/health", response_model=HealthResponse)
    def get_health(_: str = Depends(require_dashboard_auth)) -> HealthResponse:
        now = ctx.clock()
        status_snap = ctx.runner.poll_status(now=now)
        uptime_s = max(0.0, (now - ctx.runner.started_at).total_seconds())
        return HealthResponse(
            uptime_s=uptime_s,
            last_message_utc=status_snap.last_message_utc,
            accepted_count=ctx.health.accepted_count,
            rejected_count=ctx.health.rejected_count,
            duplicate_count=ctx.health.duplicate_count,
            out_of_order_count=ctx.health.out_of_order_count,
            current_status=status_snap.status,
            rule_config_version=ctx.app_config.rule_config_version,
            model_version=getattr(resolved_reasoning, "model_version", "none"),
        )

    @app.post("/api/v1/episodes/{episode_id}/confirm")
    def confirm_episode(
        episode_id: str,
        role: str = Depends(require_dashboard_auth),
    ) -> dict:
        if not ctx.runner.confirm_episode(episode_id, operator_role=role):
            raise HTTPException(status_code=404, detail="Episode not found")
        return {"episode_id": episode_id, "confirmed": True}

    @app.post("/api/v1/episodes/{episode_id}/mute")
    def mute_episode(
        episode_id: str,
        role: str = Depends(require_dashboard_auth),
    ) -> dict:
        muted_until = ctx.runner.mute_episode(episode_id, operator_role=role)
        if muted_until is None:
            raise HTTPException(status_code=404, detail="Episode not found")
        return {
            "episode_id": episode_id,
            "muted": True,
            "muted_until_utc": muted_until.isoformat(),
            "mute_duration_seconds": ctx.app_config.system.decision.mute_duration_seconds,
        }

    @app.post("/api/v1/episodes/{episode_id}/false-alarm")
    def mark_false_alarm(
        episode_id: str,
        payload: FalseAlarmRequest,
        role: str = Depends(require_dashboard_auth),
    ) -> dict:
        if not ctx.runner.mark_false_alarm(
            episode_id, operator_role=role, note=payload.note
        ):
            raise HTTPException(status_code=404, detail="Episode not found")
        return {"episode_id": episode_id, "marked_false_alarm": True}

    @app.post("/api/v1/replay/start", response_model=ReplayControlResponse)
    def start_replay(
        payload: ReplayStartRequest,
        _: str = Depends(require_dashboard_auth),
    ) -> ReplayControlResponse:
        # Restrict replay files strictly inside samples_dir
        if Path(payload.filename).name != payload.filename:
            raise HTTPException(status_code=400, detail="Filename must not contain directories")
        samples_root = ctx.samples_dir.resolve()
        candidate = (samples_root / payload.filename).resolve()
        if candidate.parent != samples_root or not candidate.exists():
            raise HTTPException(status_code=404, detail="Sample replay file not found")

        try:
            ctx.replay.start_async(candidate, speed=payload.speed)
        except ReplayValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        st = ctx.replay.status()
        return ReplayControlResponse(
            running=st["running"],
            filename=st["filename"],
            speed=st["speed"],
            processed_rows=st["processed_rows"],
            message=f"Started {payload.speed} replay of {payload.filename}",
        )

    @app.post("/api/v1/replay/stop", response_model=ReplayControlResponse)
    def stop_replay(_: str = Depends(require_dashboard_auth)) -> ReplayControlResponse:
        ctx.replay.stop()
        st = ctx.replay.status()
        return ReplayControlResponse(
            running=st["running"],
            filename=st["filename"],
            speed=st["speed"],
            processed_rows=st["processed_rows"],
            message="Replay stopped.",
        )

    return app


def main() -> None:
    secrets = load_runtime_secrets()
    app = create_app(enable_cognitive=True)
    uvicorn.run(app, host=secrets.host, port=secrets.port)


if __name__ == "__main__":
    main()
