"""Authenticated human-admin routes plus public trust and audit read routes."""

import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from creditline.config import AgentStatus
from creditline.jobs import cancel_agent_jobs

router = APIRouter()


class StatusUpdate(BaseModel):
    status: AgentStatus


class VouchRequest(BaseModel):
    from_id: str
    to_id: str
    amount: int


class RefillRequest(BaseModel):
    amount: int


class BlastRadiusRequest(BaseModel):
    agent_ids: list[str] = []
    owner_id: Optional[str] = None


class AdminAuthError(Exception):
    pass


def require_admin(request: Request, x_admin_key: Optional[str] = Header(default=None)) -> None:
    expected = request.app.state.creditline.admin_token
    if not x_admin_key or not hmac.compare_digest(x_admin_key.encode("utf-8"), expected.encode("utf-8")):
        raise AdminAuthError()


def _err(code: int, error_code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error_code": error_code, "detail": detail})


@router.post("/admin/agents/{agent_id}/status", dependencies=[Depends(require_admin)])
def set_agent_status(agent_id: str, body: StatusUpdate, request: Request):
    state = request.app.state.creditline
    with state.lock:
        agent = state.agents.get(agent_id)
        if agent is None:
            return _err(404, "AGENT_NOT_FOUND", f"Agent '{agent_id}' not found.")
        if agent.status == AgentStatus.revoked and body.status != AgentStatus.revoked:
            return _err(403, "REVOKED_IS_PERMANENT", "Revoked agents cannot be resumed or paused.")
        agent.status = body.status
        if body.status == AgentStatus.revoked:
            cancel_agent_jobs(state, agent_id, "HUMAN_REVOKE", restore_worker_link=False)
            state.trust.wipe_agent(agent_id)
        state.audit.append("AGENT_STATUS_CHANGED", "human", {"agent_id": agent_id, "status": body.status.value})
        return {"agent_id": agent.agent_id, "name": agent.name, "status": agent.status.value}


@router.post("/admin/stop/{agent_id}", dependencies=[Depends(require_admin)])
def stop_agent(agent_id: str, request: Request):
    state = request.app.state.creditline
    with state.lock:
        if agent_id not in state.agents:
            return _err(404, "AGENT_NOT_FOUND", f"Agent '{agent_id}' not found.")
        stopped = cancel_agent_jobs(state, agent_id, "HUMAN_STOP", restore_worker_link=True)
        state.audit.append("HUMAN_STOP_AGENT", "human", {"agent_id": agent_id, "stopped_jobs": stopped})
        return {"agent_id": agent_id, "stopped_jobs": stopped}


@router.post("/admin/stop_all", dependencies=[Depends(require_admin)])
def stop_all(request: Request):
    state = request.app.state.creditline
    with state.lock:
        total = sum(cancel_agent_jobs(state, aid, "HUMAN_STOP_ALL", restore_worker_link=True) for aid in list(state.agents))
        state.audit.append("HUMAN_STOP_ALL", "human", {"stopped_jobs": total})
        return {"stopped_jobs": total}


@router.post("/admin/vouch", dependencies=[Depends(require_admin)])
def admin_vouch(body: VouchRequest, request: Request):
    state = request.app.state.creditline
    try:
        capped = state.trust.vouch(body.from_id, body.to_id, body.amount)
    except ValueError as exc:
        return _err(400, str(exc), str(exc))
    state.audit.append("VOUCH_SET", "human", {"from_id": body.from_id, "to_id": body.to_id, "amount": capped})
    return {"from_id": body.from_id, "to_id": body.to_id, "amount": capped}


@router.post("/admin/refill_probation", dependencies=[Depends(require_admin)])
def admin_refill(body: RefillRequest, request: Request):
    state = request.app.state.creditline
    try:
        budget = state.trust.refill_probation(body.amount)
    except ValueError as exc:
        return _err(400, str(exc), str(exc))
    state.audit.append("PROBATION_REFILLED", "human", {"amount": body.amount, "probation_budget": budget})
    return {"probation_budget": budget}


@router.get("/trust/snapshot")
def trust_snapshot(request: Request):
    return request.app.state.creditline.trust.snapshot()


@router.post("/trust/blast_radius")
def trust_blast_radius(body: BlastRadiusRequest, request: Request):
    state = request.app.state.creditline
    targets = set(body.agent_ids)
    if body.owner_id:
        with state.lock:
            targets |= {aid for aid, card in state.cards.items() if card.owner_id == body.owner_id}
    return {"targets": sorted(targets), "blast_radius": state.trust.blast_radius(targets)}


@router.get("/audit")
def get_audit(request: Request):
    return request.app.state.creditline.audit.all_entries()


@router.get("/audit/verify")
def verify_audit(request: Request):
    ok, bad_idx = request.app.state.creditline.audit.verify_chain()
    return {"valid": ok, "first_bad_index": bad_idx}


@router.post("/reset", dependencies=[Depends(require_admin)])
def reset_network(request: Request):
    request.app.state.creditline.reset()
    return {"status": "reset"}
