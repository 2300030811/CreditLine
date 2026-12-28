"""FastAPI gateway factory for CreditLine."""

import math
import os
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Union

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from creditline.config import ADMIN_TOKEN_ENV, AUTO_SEED_ENV, DEMO_SEED_CARD_TTL_SECONDS, GATEWAY_ID, MAX_CLOCK_SKEW_SECONDS
from creditline.envelope import EnvelopeError, SignedEnvelope
from creditline.identity import decode_public_key, derive_agent_id, verify_registration_proof
from creditline.routes_admin import AdminAuthError, router as admin_router
from creditline.routes_discovery import router as discovery_router
from creditline.routes_jobs import router as jobs_router
from creditline.state import AgentRecord, AppState


class RegisterRequest(BaseModel):
    name: str
    public_key: str
    nonce: str
    timestamp: Union[bool, int, float]
    signature: str


def _resolve_admin_token(admin_token: Optional[str]) -> tuple[str, bool]:
    if admin_token and admin_token.strip():
        return admin_token, False
    env_token = os.environ.get(ADMIN_TOKEN_ENV, "")
    if env_token.strip():
        return env_token, False
    return secrets.token_urlsafe(24), True


def _err(status_code: int, error_code: str, detail: str, matched_signer_id: Optional[str] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error_code": error_code, "detail": detail, "matched_signer_id": matched_signer_id},
    )


def create_app(admin_token: Optional[str] = None) -> FastAPI:
    token, generated = _resolve_admin_token(admin_token)
    state = AppState(admin_token=token)

    seeded = False

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        nonlocal seeded
        if generated:
            print(f"[CreditLine] Runtime admin token: {token}", flush=True)
        if os.environ.get(AUTO_SEED_ENV) == "1" and not seeded:
            from fastapi.testclient import TestClient
            from demo import seed_demo
            try:
                # Plain TestClient(app) without 'with' seeds this exact instance without re-entering lifespan.
                out = seed_demo(TestClient(_app), token, card_ttl=DEMO_SEED_CARD_TTL_SECONDS, quiet=True)
                if not out["audit"]["valid"]:
                    raise RuntimeError("Auto-seeded audit chain failed verification.")
                seeded = True
                print("[CreditLine] Auto-seeded demo network (5 agents, 10 questions, 7d card TTL)", flush=True)
            except Exception as exc:
                print(f"[CreditLine] ERROR: Auto-seed failed ({type(exc).__name__}: {exc})", flush=True)
                raise
        yield

    app = FastAPI(title="CreditLine Gateway", lifespan=lifespan)
    app.state.creditline = state
    app.include_router(admin_router)
    app.include_router(discovery_router)
    app.include_router(jobs_router)

    @app.exception_handler(AdminAuthError)
    async def handle_admin_auth(_req: Request, _exc: AdminAuthError):
        return _err(403, "ADMIN_AUTH_REQUIRED", "Valid X-Admin-Key header required.")

    @app.get("/")
    def dashboard():
        return FileResponse(Path(__file__).resolve().parent.parent / "dashboard" / "index.html")

    @app.post("/register")
    def register(req: RegisterRequest):
        if not req.name or not req.name.strip():
            return _err(400, "INVALID_NAME", "Agent name must be non-empty.")
        if not req.nonce or not req.nonce.strip():
            return _err(400, "INVALID_NONCE", "Registration nonce must be non-empty.")
        try:
            pub = decode_public_key(req.public_key)
        except ValueError as exc:
            return _err(400, "INVALID_PUBLIC_KEY", str(exc))
        now = time.time()
        ts = req.timestamp
        if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts) or abs(now - ts) > MAX_CLOCK_SKEW_SECONDS:
            return _err(401, "TIMESTAMP_OUT_OF_RANGE", "Registration timestamp outside allowed clock skew.")
        if not verify_registration_proof(pub, req.name, req.public_key, req.nonce, ts, req.signature):
            return _err(401, "INVALID_SIGNATURE", "Registration proof-of-possession failed.")
        agent_id = derive_agent_id(pub.public_bytes_raw())
        with state.lock:
            if agent_id in state.agents:
                return _err(409, "DUPLICATE_PUBLIC_KEY", "Public key is already registered.")
            state.agents[agent_id] = AgentRecord(
                agent_id=agent_id, name=req.name, public_key=req.public_key, registered_at=now
            )
        return {"agent_id": agent_id, "name": req.name, "status": "active"}

    @app.post("/messages")
    def receive_message(envelope: SignedEnvelope):
        try:
            state.verify_signed(envelope, GATEWAY_ID)
        except EnvelopeError as exc:
            state.handle_envelope_error(exc)
            status = 403 if exc.error_code == "AGENT_NOT_ACTIVE" else 401
            return _err(status, exc.error_code, exc.detail, exc.matched_signer_id)
        return {"status": "accepted", "sender": envelope.sender, "recipient": envelope.recipient, "msg_type": envelope.msg_type}

    return app


app = create_app()
