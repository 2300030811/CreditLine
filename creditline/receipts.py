"""Ed25519-signed completion receipts bound to exact job results and settlement events."""

import hashlib
import secrets
import time
from typing import Any

from creditline.identity import canonical_json, decode_public_key, sign_payload, verify_payload
from creditline.verifier import VERIFIER_VERSION


def funding_source_for(state, job_id: str, is_surprise: bool = False) -> str:
    if is_surprise:
        return "surprise"
    res = state.trust.reservations.get(job_id)
    if res is None:
        return "unknown"
    return "probation" if res.is_probation else "human_backed"


def hash_result(result: Any) -> str:
    if result is None:
        return hashlib.sha256(b"null").hexdigest()
    return hashlib.sha256(canonical_json(result if isinstance(result, dict) else {})).hexdigest()


def issue_receipt(
    state,
    job,
    outcome: str,
    reason: str,
    funding_source: str,
    settlement_event_index: int,
) -> dict[str, Any]:
    if any(r["job_id"] == job.job_id for r in state.receipts):
        raise ValueError("DUPLICATE_RECEIPT")
    payload = {
        "receipt_id": secrets.token_hex(8),
        "job_id": job.job_id,
        "worker_id": job.worker_id,
        "hirer_id": job.hirer_id,
        "result_hash": hash_result(job.result),
        "verification_outcome": outcome,
        "reason": reason,
        "verifier_version": VERIFIER_VERSION,
        "funding_source": funding_source,
        "settlement_event_index": settlement_event_index,
        "timestamp": time.time(),
    }
    receipt = {**payload, "signature": sign_payload(state.gateway_priv, payload)}
    state.receipts.append(receipt)
    return dict(receipt)


def verify_receipt(receipt: Any, gateway_pub_b64: str) -> bool:
    if not isinstance(receipt, dict) or not isinstance(receipt.get("signature"), str):
        return False
    try:
        pub = decode_public_key(gateway_pub_b64)
    except ValueError:
        return False
    payload = {k: v for k, v in receipt.items() if k != "signature"}
    return verify_payload(pub, payload, receipt["signature"])
