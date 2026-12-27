"""SignedEnvelope model and strict verification with nonce replay defense."""

import math
import threading
import time
from typing import Any, Callable, Iterable, Optional, Union

from pydantic import BaseModel

from creditline.config import AgentStatus, MAX_CLOCK_SKEW_SECONDS, NONCE_TTL_SECONDS
from creditline.identity import decode_public_key, verify_payload


class SignedEnvelope(BaseModel):
    sender: str
    recipient: str
    msg_type: str
    body: dict[str, Any]
    nonce: str
    timestamp: Union[bool, int, float]
    signature: str


class EnvelopeError(ValueError):
    def __init__(self, error_code: str, detail: str, matched_signer_id: Optional[str] = None):
        super().__init__(detail)
        self.error_code = error_code
        self.detail = detail
        self.matched_signer_id = matched_signer_id


def signing_payload(envelope: SignedEnvelope) -> dict[str, Any]:
    return {
        "sender": envelope.sender,
        "recipient": envelope.recipient,
        "msg_type": envelope.msg_type,
        "body": envelope.body,
        "nonce": envelope.nonce,
        "timestamp": envelope.timestamp,
    }


def _is_valid_timestamp(ts: Any, now: float) -> bool:
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or not math.isfinite(ts):
        return False
    return abs(now - ts) <= MAX_CLOCK_SKEW_SECONDS


class EnvelopeVerifier:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._seen: dict[tuple[str, str], float] = {}

    def clear(self) -> None:
        with self._lock:
            self._seen.clear()

    def _prune(self, now: float) -> None:
        cutoff = now - NONCE_TTL_SECONDS
        stale = [k for k, seen_at in self._seen.items() if seen_at < cutoff]
        for k in stale:
            del self._seen[k]

    def verify(
        self,
        envelope: SignedEnvelope,
        expected_recipient: str,
        agent_lookup: Callable[[str], Any],
        all_agents_fn: Callable[[], Iterable[Any]],
        now: Optional[float] = None,
    ) -> Any:
        now = time.time() if now is None else now
        sender = agent_lookup(envelope.sender)
        if sender is None:
            raise EnvelopeError("UNKNOWN_SENDER", f"Sender '{envelope.sender}' is not registered.")
        if sender.status != AgentStatus.active:
            raise EnvelopeError("AGENT_NOT_ACTIVE", f"Sender '{envelope.sender}' is {sender.status.value}.")
        if envelope.recipient != expected_recipient:
            raise EnvelopeError("WRONG_RECIPIENT", f"Expected recipient '{expected_recipient}'.")
        if not _is_valid_timestamp(envelope.timestamp, now):
            raise EnvelopeError("TIMESTAMP_OUT_OF_RANGE", "Envelope timestamp outside allowed clock skew.")

        payload = signing_payload(envelope)
        sender_pub = decode_public_key(sender.public_key)
        if not verify_payload(sender_pub, payload, envelope.signature):
            matched = None
            for other in all_agents_fn():
                if other.agent_id == sender.agent_id:
                    continue
                if verify_payload(decode_public_key(other.public_key), payload, envelope.signature):
                    matched = other.agent_id
                    break
            raise EnvelopeError("INVALID_SIGNATURE", "Envelope signature verification failed.", matched_signer_id=matched)

        if not envelope.nonce or not envelope.nonce.strip():
            raise EnvelopeError("INVALID_NONCE", "Envelope nonce must be non-empty.")

        key = (envelope.sender, envelope.nonce)
        with self._lock:
            self._prune(now)
            if key in self._seen:
                raise EnvelopeError("REPLAY_DETECTED", "Envelope nonce was already used.")
            self._seen[key] = now
        return sender
