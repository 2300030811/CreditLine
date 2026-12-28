"""Job lifecycle and review HTTP routes."""

import hmac
import json
from typing import Optional

from fastapi import APIRouter, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from creditline.config import GATEWAY_ID
from creditline.envelope import EnvelopeError, SignedEnvelope
from creditline.identity import encode_public_key
from creditline.jobs import JobError, create_job, sanitize_job, submit_result, submit_review
from creditline.registry import verify_agent_card
from creditline.settle import settle_worksheet
from creditline.surprise import settle_surprise_job
from creditline.verifier import VERIFIER_VERSION

router = APIRouter()


def _err(code: int, error_code: str, detail: str, matched_signer_id: Optional[str] = None) -> JSONResponse:
    return JSONResponse(status_code=code, content={"error_code": error_code, "detail": detail, "matched_signer_id": matched_signer_id})


def _verify_or_resp(state, envelope: SignedEnvelope):
    try:
        return state.verify_signed(envelope, GATEWAY_ID), None
    except EnvelopeError as exc:
        state.handle_envelope_error(exc)
        return None, _err(403 if exc.error_code == "AGENT_NOT_ACTIVE" else 401, exc.error_code, exc.detail, exc.matched_signer_id)


async def _parse_settle_auth(state, request: Request, x_admin_key: Optional[str]):
    try:
        data = await request.json()
    except (json.JSONDecodeError, ValueError):
        return None, None, _err(400, "INVALID_JSON", "Malformed JSON body.")
    if not isinstance(data, dict):
        return None, None, _err(400, "INVALID_JSON", "Request body must be a JSON object.")
    is_admin = bool(x_admin_key and hmac.compare_digest(x_admin_key.encode("utf-8"), state.admin_token.encode("utf-8")))
    if is_admin and "signature" not in data:
        return None, data, None
    try:
        env = SignedEnvelope(**data)
    except (ValidationError, TypeError) as exc:
        return None, None, _err(401, "INVALID_ENVELOPE", str(exc))
    sender, bad = _verify_or_resp(state, env)
    if bad:
        return None, None, bad
    return sender.agent_id, env.body, None


@router.post("/jobs/create")
def api_create_job(envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    sender, bad = _verify_or_resp(state, envelope)
    if bad:
        return bad
    b = envelope.body
    with state.lock:
        card = state.cards.get(sender.agent_id)
    if card is None or not verify_agent_card(card)[0] or not card.can_hire:
        return _err(403, "NOT_AUTHORIZED_TO_HIRE", "Caller lacks a valid card with can_hire=true.")
    try:
        job = create_job(state, sender.agent_id, b.get("worker_id", ""), b.get("job_type", ""),
                         b.get("job_size"), b.get("public_payload", {}), b.get("timeout_seconds"))
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)
    return sanitize_job(job)


@router.post("/jobs/{job_id}/submit")
def api_submit_job(job_id: str, envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    sender, bad = _verify_or_resp(state, envelope)
    if bad:
        return bad
    try:
        job = submit_result(state, job_id, sender.agent_id, envelope.body)
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)
    return sanitize_job(job)


@router.post("/jobs/{job_id}/settle")
async def api_settle_job(job_id: str, request: Request, x_admin_key: Optional[str] = Header(default=None)):
    state = request.app.state.creditline
    actor_id, body, bad = await _parse_settle_auth(state, request, x_admin_key)
    if bad:
        return bad
    try:
        return settle_worksheet(state, job_id, actor_id, body.get("solver1_job_id"), body.get("solver2_job_id"))
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)


@router.post("/jobs/{job_id}/settle_surprise")
async def api_settle_surprise(job_id: str, request: Request, x_admin_key: Optional[str] = Header(default=None)):
    state = request.app.state.creditline
    actor_id, _body, bad = await _parse_settle_auth(state, request, x_admin_key)
    if bad:
        return bad
    try:
        return settle_surprise_job(state, job_id, actor_id)
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)


@router.get("/receipts")
def api_list_receipts(request: Request, job_id: Optional[str] = None, worker_id: Optional[str] = None):
    state = request.app.state.creditline
    with state.lock:
        out = [dict(r) for r in state.receipts]
    if job_id is not None:
        out = [r for r in out if r["job_id"] == job_id]
    if worker_id is not None:
        out = [r for r in out if r["worker_id"] == worker_id]
    return out


@router.get("/receipts/pubkey")
def api_receipts_pubkey(request: Request):
    state = request.app.state.creditline
    return {
        "gateway_id": GATEWAY_ID,
        "public_key": encode_public_key(state.gateway_pub),
        "verifier_version": VERIFIER_VERSION,
    }


@router.get("/jobs")
def api_list_jobs(request: Request):
    state = request.app.state.creditline
    with state.lock:
        return [sanitize_job(j) for j in state.jobs.values()]


@router.post("/reviews")
def api_create_review(envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    sender, bad = _verify_or_resp(state, envelope)
    if bad:
        return bad
    b = envelope.body
    try:
        return submit_review(state, b.get("job_id", ""), sender.agent_id, b.get("rating"), b.get("comment", ""))
    except JobError as exc:
        return _err(exc.status_code, exc.error_code, exc.detail)


@router.get("/reviews/summary")
def api_reviews_summary(request: Request):
    state = request.app.state.creditline
    with state.lock:
        by_worker: dict[str, list[int]] = {}
        for r in state.reviews:
            by_worker.setdefault(r["worker_id"], []).append(r["rating"])
        return {wid: {"count": len(vals), "avg": round(sum(vals) / len(vals), 2)} for wid, vals in by_worker.items()}
