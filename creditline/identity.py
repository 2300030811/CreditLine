"""Ed25519 identity, canonical JSON, signing, and registration proof helpers."""

import base64
import binascii
import hashlib
import json
import re
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

RAW_KEY_BYTES = 32
SIGNATURE_BYTES = 64
_B64U_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def generate_keypair() -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    priv = Ed25519PrivateKey.generate()
    return priv, priv.public_key()


def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64u_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text or len(text) % 4 == 1 or not _B64U_RE.fullmatch(text):
        raise ValueError("Invalid base64url string")
    padded = text + "=" * (-len(text) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Malformed base64url encoding") from exc
    if b64u_encode(raw) != text:
        raise ValueError("Non-canonical base64url encoding")
    return raw


def encode_public_key(pub: Ed25519PublicKey) -> str:
    return b64u_encode(pub.public_bytes_raw())


def decode_public_key(pub_b64: str) -> Ed25519PublicKey:
    raw = b64u_decode(pub_b64)
    if len(raw) != RAW_KEY_BYTES:
        raise ValueError("Ed25519 public key must be 32 raw bytes")
    return Ed25519PublicKey.from_public_bytes(raw)


def encode_private_key(priv: Ed25519PrivateKey) -> str:
    return b64u_encode(priv.private_bytes_raw())


def decode_private_key(priv_b64: str) -> Ed25519PrivateKey:
    raw = b64u_decode(priv_b64)
    if len(raw) != RAW_KEY_BYTES:
        raise ValueError("Ed25519 private key must be 32 raw bytes")
    return Ed25519PrivateKey.from_private_bytes(raw)


def derive_agent_id(public_key_bytes: bytes) -> str:
    return hashlib.sha256(public_key_bytes).hexdigest()[:32]


def canonical_json(data: dict[str, Any]) -> bytes:
    return json.dumps(
        data, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def sign_payload(private_key: Ed25519PrivateKey, payload: dict[str, Any]) -> str:
    return b64u_encode(private_key.sign(canonical_json(payload)))


def verify_payload(public_key: Ed25519PublicKey, payload: dict[str, Any], sig_b64: str) -> bool:
    try:
        sig = b64u_decode(sig_b64)
        if len(sig) != SIGNATURE_BYTES:
            return False
        public_key.verify(sig, canonical_json(payload))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def build_registration_payload(name: str, public_key_b64: str, nonce: str, timestamp: float) -> dict[str, Any]:
    return {
        "action": "register",
        "name": name,
        "public_key": public_key_b64,
        "nonce": nonce,
        "timestamp": timestamp,
    }


def verify_registration_proof(
    public_key: Ed25519PublicKey, name: str, public_key_b64: str, nonce: str, timestamp: float, signature: str
) -> bool:
    payload = build_registration_payload(name, public_key_b64, nonce, timestamp)
    return verify_payload(public_key, payload, signature)
