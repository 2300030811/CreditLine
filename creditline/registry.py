"""Owner-signed AgentCards, single-use live challenges, and partner discovery."""

import math
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional, Union

from pydantic import BaseModel

from creditline.config import AgentStatus, CHALLENGE_TTL_SECONDS
from creditline.identity import decode_public_key, derive_agent_id, sign_payload, verify_payload


class AgentCard(BaseModel):
    agent_id: str
    owner_id: str
    owner_public_key: str
    skills: list[str]
    can_hire: bool
    max_job_size: int
    expires_at: Union[bool, int, float]
    owner_signature: str


def card_signing_payload(f: dict[str, Any]) -> dict[str, Any]:
    return {k: f[k] for k in ("agent_id", "owner_id", "owner_public_key", "skills", "can_hire", "max_job_size", "expires_at")}


def sign_agent_card(
    owner_private_key, agent_id: str, owner_public_key: str,
    skills: list[str], can_hire: bool, max_job_size: int, expires_at: float,
) -> AgentCard:
    owner_pub = decode_public_key(owner_public_key)
    fields = {"agent_id": agent_id, "owner_id": derive_agent_id(owner_pub.public_bytes_raw()),
              "owner_public_key": owner_public_key, "skills": list(skills), "can_hire": can_hire,
              "max_job_size": max_job_size, "expires_at": expires_at}
    return AgentCard(**fields, owner_signature=sign_payload(owner_private_key, card_signing_payload(fields)))


def verify_agent_card(card: AgentCard, now: Optional[float] = None) -> tuple[bool, str]:
    now = time.time() if now is None else now
    exp = card.expires_at
    if isinstance(exp, bool) or not isinstance(exp, (int, float)) or not math.isfinite(exp):
        return False, "INVALID_CARD"
    if type(card.max_job_size) is not int or card.max_job_size <= 0 or type(card.can_hire) is not bool:
        return False, "INVALID_CARD"
    try:
        owner_pub = decode_public_key(card.owner_public_key)
    except ValueError:
        return False, "INVALID_CARD"
    if card.owner_id != derive_agent_id(owner_pub.public_bytes_raw()):
        return False, "INVALID_CARD"
    if not verify_payload(owner_pub, card_signing_payload(card.model_dump()), card.owner_signature):
        return False, "INVALID_CARD"
    return (False, "CARD_EXPIRED") if exp <= now else (True, "OK")


def challenge_payload(agent_id: str, challenge_nonce: str, issued_at: float) -> dict[str, Any]:
    return {"agent_id": agent_id, "challenge_nonce": challenge_nonce, "issued_at": issued_at}


def sign_challenge(agent_priv, agent_id: str, challenge_nonce: str, issued_at: float) -> str:
    return sign_payload(agent_priv, challenge_payload(agent_id, challenge_nonce, issued_at))


@dataclass
class _ChallengeRecord:
    requester_id: str
    issued_at: float
    expires_at: float
    used: bool = False


class ChallengeStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[tuple[str, str], _ChallengeRecord] = {}

    def clear(self) -> None:
        with self._lock:
            self._records.clear()

    def issue(self, requester_id: str, candidate_ids: list[str], now: Optional[float] = None) -> dict[str, dict[str, Any]]:
        now = time.time() if now is None else now
        out: dict[str, dict[str, Any]] = {}
        with self._lock:
            self._records = {k: v for k, v in self._records.items() if v.expires_at >= now and not v.used}
            for cid in candidate_ids:
                nonce, exp = secrets.token_urlsafe(16), now + CHALLENGE_TTL_SECONDS
                self._records[(cid, nonce)] = _ChallengeRecord(requester_id, now, exp)
                out[cid] = {"challenge_nonce": nonce, "issued_at": now, "expires_at": exp}
        return out

    def consume_and_verify(
        self, requester_id: str, agent_id: str, pub_b64: str, response: Any, now: Optional[float] = None
    ) -> bool:
        now = time.time() if now is None else now
        if not isinstance(response, dict):
            return False
        nonce, sig = response.get("challenge_nonce"), response.get("signature")
        if not isinstance(nonce, str) or not isinstance(sig, str):
            return False
        with self._lock:
            rec = self._records.get((agent_id, nonce))
            if rec is None or rec.requester_id != requester_id or rec.used:
                return False
            rec.used = True
        if now > rec.expires_at:
            return False
        return verify_payload(decode_public_key(pub_b64), challenge_payload(agent_id, nonce, rec.issued_at), sig)


def _reject_reason(req_id, aid, agent, card, skill, size, excluded, ch_fn, now) -> Optional[str]:
    if card is None:
        return "MISSING_CARD"
    if skill not in card.skills:
        return "MISSING_SKILL"
    if agent.status != AgentStatus.active:
        return "NOT_ACTIVE"
    if aid == req_id:
        return "SELF_HIRE_FORBIDDEN"
    if card.owner_id in excluded:
        return "SAME_OWNER_CONFLICT"
    ok, card_err = verify_agent_card(card, now=now)
    if not ok:
        return card_err
    if card.max_job_size < size:
        return "EXCEEDS_CARD_MAX_JOB_SIZE"
    return None if ch_fn(aid) else "FAILED_LIVE_CHALLENGE"


def discover_partner(
    requester_id: str, required_skill: str, requested_size: int,
    agents: dict[str, Any], cards: dict[str, AgentCard],
    trust_fn: Callable[[str, str], int], probation_fn: Callable[[str, int], bool],
    challenge_fn: Callable[[str], bool], exclude_owner_ids: Optional[set[str]] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    now, excluded = (time.time() if now is None else now), set(exclude_owner_ids or ())
    log, passing = [], []
    for aid in sorted(agents):
        ag = agents[aid]
        reason = _reject_reason(requester_id, aid, ag, cards.get(aid), required_skill, requested_size, excluded, challenge_fn, now)
        if reason is not None:
            log.append({"agent_id": aid, "name": ag.name, "decision": "rejected", "reason": reason, "trust": 0})
        else:
            score = trust_fn(requester_id, aid)
            passing.append((score, aid))
            log.append({"agent_id": aid, "name": ag.name, "decision": "eligible", "reason": "OK", "trust": score})
    passing.sort(key=lambda pair: (-pair[0], pair[1]))
    for mode, check in (("trusted", lambda s, _a: s >= requested_size), ("probation", lambda _s, a: probation_fn(a, requested_size))):
        for score, aid in passing:
            if check(score, aid):
                return {"selected_agent_id": aid, "mode": mode, "selected_trust": score, "candidates_log": log}
    return {"selected_agent_id": None, "mode": "none", "selected_trust": 0, "candidates_log": log}
