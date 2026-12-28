"""Authenticated human-admin routes plus public trust and audit read routes."""

import hmac
from typing import Optional

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from creditline.config import AgentStatus, GATEWAY_ID, HUMAN_ROOT_ID, PROBATION_MAX_JOB_SIZE
from creditline.flow import layered_max_flow_3hop
from creditline.identity import encode_public_key
from creditline.jobs import JobError, cancel_agent_jobs, sanitize_job
from creditline.registry import verify_agent_card
from creditline.surprise import create_surprise_job
from creditline.verifier import VERIFIER_VERSION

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


class SurpriseRequest(BaseModel):
    hirer_id: Optional[str] = None
    timeout_seconds: Optional[float] = None


class AdminAuthError(Exception):
    pass


def require_admin(request: Request, x_admin_key: Optional[str] = Header(default=None)) -> None:
    expected = request.app.state.creditline.admin_token
    if not x_admin_key or not hmac.compare_digest(x_admin_key.encode("utf-8"), expected.encode("utf-8")):
        raise AdminAuthError()


def _err(code: int, error_code: str, detail: str) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error_code": error_code, "detail": detail})


@router.get("/admin/auth/check", dependencies=[Depends(require_admin)])
def check_admin_auth():
    return {"authenticated": True}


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
            state.trust.wipe_agent(agent_id)
            cancel_agent_jobs(state, agent_id, "HUMAN_REVOKE", restore_worker_link=False)
        elif body.status == AgentStatus.paused:
            cancel_agent_jobs(state, agent_id, "HUMAN_PAUSE", restore_worker_link=True)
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
    with state.lock:
        for aid in (body.from_id, body.to_id):
            if aid == HUMAN_ROOT_ID:
                continue
            ag = state.agents.get(aid)
            if ag is None:
                return _err(404, "AGENT_NOT_FOUND", f"Agent '{aid}' not found.")
            if ag.status == AgentStatus.revoked or state.trust.is_revoked(aid):
                return _err(403, "AGENT_REVOKED", f"Agent '{aid}' is revoked.")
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


def _resolve_targets(state, body: BlastRadiusRequest) -> set[str]:
    targets = set(body.agent_ids)
    if body.owner_id:
        with state.lock:
            targets |= {aid for aid, card in state.cards.items() if card.owner_id == body.owner_id}
    return targets


@router.post("/trust/blast_radius")
def trust_blast_radius(body: BlastRadiusRequest, request: Request):
    state = request.app.state.creditline
    targets = _resolve_targets(state, body)
    return {"targets": sorted(targets), "blast_radius": state.trust.blast_radius(targets)}


@router.post("/trust/simulate")
def trust_simulate(body: BlastRadiusRequest, request: Request):
    state = request.app.state.creditline
    targets = _resolve_targets(state, body)
    return state.trust.simulate_compromise(targets)


@router.post("/admin/surprise/{worker_id}", dependencies=[Depends(require_admin)])
def trigger_surprise(worker_id: str, request: Request, body: Optional[SurpriseRequest] = None):
    state = request.app.state.creditline
    req = body or SurpriseRequest()
    try:
        job = create_surprise_job(state, req.hirer_id, worker_id, req.timeout_seconds)
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)
    return sanitize_job(job)


@router.get("/state/export")
def export_state(request: Request):
    state = request.app.state.creditline
    with state.lock:
        snap = state.trust.snapshot()
        agents = []
        for aid in sorted(state.agents):
            ag, card = state.agents[aid], state.cards.get(aid)
            agents.append({
                "agent_id": aid,
                "name": ag.name,
                "status": ag.status.value,
                "owner_id": card.owner_id if card else None,
                "skills": card.skills if card else [],
                "can_hire": card.can_hire if card else False,
                "max_job_size": card.max_job_size if card else 0,
                "card_valid": verify_agent_card(card)[0] if card else False,
                "human_backed_credit": layered_max_flow_3hop(snap["links"], HUMAN_ROOT_ID, {aid}),
                "earned_reputation": snap["earned_reputation"].get(aid, 0),
                "probation_available": 0 if aid in snap["probation_banned"] else min(PROBATION_MAX_JOB_SIZE, snap["probation_budget"]),
            })
        jobs = [sanitize_job(j) for j in state.jobs.values()]
        receipts = [dict(r) for r in state.receipts]
        audit_entries = state.audit.all_entries()
        ok, bad_idx = state.audit.verify_chain()
    return {
        "gateway_id": GATEWAY_ID,
        "gateway_public_key": encode_public_key(state.gateway_pub),
        "verifier_version": VERIFIER_VERSION,
        "agents": agents,
        "trust": snap,
        "jobs": jobs,
        "receipts": receipts,
        "audit": audit_entries,
        "audit_verify": {"valid": ok, "first_bad_index": bad_idx},
    }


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
