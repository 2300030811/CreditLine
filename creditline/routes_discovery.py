"""Agent card publishing, profile listing, live challenges, and discovery routes."""

from typing import Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from creditline.config import GATEWAY_ID
from creditline.envelope import EnvelopeError, SignedEnvelope
from creditline.registry import AgentCard, discover_partner, verify_agent_card

router = APIRouter()


def _err(status_code: int, error_code: str, detail: str, matched_signer_id: Optional[str] = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error_code": error_code, "detail": detail, "matched_signer_id": matched_signer_id},
    )


def _check_can_hire(state, agent_id: str) -> Optional[JSONResponse]:
    with state.lock:
        card = state.cards.get(agent_id)
    if card is None or not verify_agent_card(card)[0] or not card.can_hire:
        return _err(403, "NOT_AUTHORIZED_TO_HIRE", "Caller lacks a valid card with can_hire=true.")
    return None


@router.post("/cards")
def publish_card(envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    try:
        sender = state.verify_signed(envelope, GATEWAY_ID)
    except EnvelopeError as exc:
        state.handle_envelope_error(exc)
        return _err(403 if exc.error_code == "AGENT_NOT_ACTIVE" else 401, exc.error_code, exc.detail, exc.matched_signer_id)
    try:
        card = AgentCard(**envelope.body)
    except (ValidationError, TypeError) as exc:
        return _err(400, "INVALID_CARD", str(exc))
    if card.agent_id != sender.agent_id:
        return _err(403, "CARD_AGENT_MISMATCH", "Card agent_id must match envelope sender.")
    ok, code = verify_agent_card(card)
    if not ok:
        return _err(403, code, f"Agent card validation failed: {code}.")
    with state.lock:
        state.cards[card.agent_id] = card
    return {"status": "published", "agent_id": card.agent_id, "owner_id": card.owner_id}


@router.get("/agents")
def list_agents(request: Request):
    state = request.app.state.creditline
    with state.lock:
        by_w: dict[str, list[int]] = {}
        for rev in state.reviews:
            by_w.setdefault(rev["worker_id"], []).append(rev["rating"])
        out = []
        for aid in sorted(state.agents):
            ag, card = state.agents[aid], state.cards.get(aid)
            vals = by_w.get(aid, [])
            valid = verify_agent_card(card)[0] if card else False
            human_credit = state.trust.effective_limit(aid)
            out.append({
                "agent_id": aid, "name": ag.name, "status": ag.status.value,
                "owner_id": card.owner_id if card else None,
                "skills": card.skills if card else [],
                "can_hire": card.can_hire if card else False,
                "max_job_size": card.max_job_size if card else 0,
                "expires_at": card.expires_at if card else None,
                "card_valid": valid,
                "credit_limit": human_credit,
                "human_backed_credit": human_credit,
                "earned_reputation": state.trust.get_earned_reputation(aid),
                "probation_available": state.trust.available_probation(aid),
                "probation_banned": aid in state.trust.probation_banned,
                "naive_rating": round(sum(vals) / len(vals), 2) if vals else None,
            })
    return out


@router.post("/challenges")
def issue_challenges(envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    try:
        sender = state.verify_signed(envelope, GATEWAY_ID)
    except EnvelopeError as exc:
        state.handle_envelope_error(exc)
        return _err(403 if exc.error_code == "AGENT_NOT_ACTIVE" else 401, exc.error_code, exc.detail, exc.matched_signer_id)
    denied = _check_can_hire(state, sender.agent_id)
    if denied:
        return denied
    cids = envelope.body.get("candidate_ids")
    if not isinstance(cids, list) or not all(isinstance(x, str) for x in cids):
        return _err(400, "INVALID_CANDIDATES", "candidate_ids must be a list of strings.")
    with state.lock:
        known = [cid for cid in cids if cid in state.agents]
    return {"challenges": state.challenges.issue(sender.agent_id, known)}


@router.post("/discover")
def discover(envelope: SignedEnvelope, request: Request):
    state = request.app.state.creditline
    try:
        sender = state.verify_signed(envelope, GATEWAY_ID)
    except EnvelopeError as exc:
        state.handle_envelope_error(exc)
        return _err(403 if exc.error_code == "AGENT_NOT_ACTIVE" else 401, exc.error_code, exc.detail, exc.matched_signer_id)
    denied = _check_can_hire(state, sender.agent_id)
    if denied:
        return denied
    body = envelope.body
    skill, size = body.get("required_skill"), body.get("requested_size")
    if not isinstance(skill, str) or not skill or type(size) is not int or size <= 0:
        return _err(400, "INVALID_DISCOVERY_REQUEST", "required_skill (str) and positive int requested_size required.")
    excluded = body.get("exclude_owner_ids") or []
    responses = body.get("challenge_responses") or {}
    if not isinstance(excluded, list) or not isinstance(responses, dict):
        return _err(400, "INVALID_DISCOVERY_REQUEST", "exclude_owner_ids must be list and challenge_responses dict.")
    with state.lock:
        agents, cards = dict(state.agents), dict(state.cards)

    def _check_chal(aid: str) -> bool:
        return state.challenges.consume_and_verify(sender.agent_id, aid, agents[aid].public_key, responses.get(aid))

    res = discover_partner(
        sender.agent_id, skill, size, agents, cards,
        trust_fn=state.trust.hire_capacity, probation_fn=state.trust.can_use_probation,
        challenge_fn=_check_chal, exclude_owner_ids=set(excluded),
    )
    state.audit.append("DISCOVERY", sender.agent_id, {"skill": skill, "size": size, "selected": res["selected_agent_id"], "mode": res["mode"], "candidates": res["candidates_log"]})
    return res
