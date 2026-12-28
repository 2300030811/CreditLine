"""Shared runtime container for CreditLine state."""

import threading
from dataclasses import dataclass, field
from typing import Any

from creditline.audit import AuditLedger
from creditline.config import AgentStatus
from creditline.envelope import EnvelopeError, EnvelopeVerifier
from creditline.identity import generate_keypair
from creditline.registry import AgentCard, ChallengeStore
from creditline.trust import TrustEngine


def _gen_key():
    return generate_keypair()


@dataclass
class AgentRecord:
    agent_id: str
    name: str
    public_key: str
    registered_at: float
    status: AgentStatus = AgentStatus.active


@dataclass
class AppState:
    admin_token: str
    lock: threading.Lock = field(default_factory=threading.Lock)
    agents: dict[str, AgentRecord] = field(default_factory=dict)
    cards: dict[str, AgentCard] = field(default_factory=dict)
    challenges: ChallengeStore = field(default_factory=ChallengeStore)
    trust: TrustEngine = field(default_factory=TrustEngine)
    audit: AuditLedger = field(default_factory=AuditLedger)
    jobs: dict[str, Any] = field(default_factory=dict)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    receipts: list[dict[str, Any]] = field(default_factory=list)
    seen_equations: set[tuple[int, int, int]] = field(default_factory=set)
    seen_stories: set[str] = field(default_factory=set)
    verifier: EnvelopeVerifier = field(default_factory=EnvelopeVerifier)
    _gateway_keys: tuple[Any, Any] = field(default_factory=_gen_key)

    @property
    def gateway_priv(self):
        return self._gateway_keys[0]

    @property
    def gateway_pub(self):
        return self._gateway_keys[1]

    def reset(self) -> None:
        with self.lock:
            self.agents.clear()
            self.cards.clear()
            self.challenges.clear()
            self.trust.reset()
            self.audit.clear()
            self.jobs.clear()
            self.reviews.clear()
            self.receipts.clear()
            self.seen_equations.clear()
            self.seen_stories.clear()
            self.verifier.clear()

    def verify_signed(self, envelope, expected_recipient: str):
        with self.lock:
            agent_map = dict(self.agents)
        return self.verifier.verify(envelope, expected_recipient, agent_map.get, agent_map.values)

    def handle_envelope_error(self, exc: EnvelopeError) -> None:
        if exc.error_code == "INVALID_SIGNATURE" and exc.matched_signer_id:
            from creditline.jobs import cancel_agent_jobs
            with self.lock:
                self.trust.wipe_agent(exc.matched_signer_id)
                cancel_agent_jobs(self, exc.matched_signer_id, "IMPERSONATION_WIPE", restore_worker_link=False)
                self.audit.append("IMPERSONATION_BLOCKED", exc.matched_signer_id, {"detail": exc.detail})
        elif exc.error_code in ("REPLAY_DETECTED", "INVALID_SIGNATURE", "WRONG_RECIPIENT"):
            self.audit.append(exc.error_code, "gateway", {"detail": exc.detail})
