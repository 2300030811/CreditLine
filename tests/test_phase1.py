import time
from fastapi.testclient import TestClient

from creditline.config import GATEWAY_ID
from creditline.gateway import create_app
from creditline.identity import (
    build_registration_payload,
    decode_public_key,
    derive_agent_id,
    encode_public_key,
    generate_keypair,
    sign_payload,
)

ADMIN = "ephemeral-test-token"
ADMIN_HDR = {"X-Admin-Key": ADMIN}


def _reg_body(name, priv, pub, nonce="r1", ts=None, sign_priv=None):
    pub_b64, ts = encode_public_key(pub), time.time() if ts is None else ts
    sig = sign_payload(sign_priv or priv, build_registration_payload(name, pub_b64, nonce, ts))
    return {"name": name, "public_key": pub_b64, "nonce": nonce, "timestamp": ts, "signature": sig}

def _register(client, name, nonce="r1"):
    priv, pub = generate_keypair()
    r = client.post("/register", json=_reg_body(name, priv, pub, nonce=nonce))
    assert r.status_code == 200, r.text
    return r.json()["agent_id"], priv, pub

def _env(sender, priv, body=None, recipient=GATEWAY_ID, msg_type="ping", nonce="n1", ts=None):
    unsigned = {"sender": sender, "recipient": recipient, "msg_type": msg_type,
                "body": {} if body is None else body, "nonce": nonce, "timestamp": time.time() if ts is None else ts}
    return {**unsigned, "signature": sign_payload(priv, unsigned)}

def _client():
    return TestClient(create_app(admin_token=ADMIN))


def test_registration_and_duplicate_name_allowed():
    c = _client()
    priv, pub = generate_keypair()
    r = c.post("/register", json=_reg_body("Author", priv, pub))
    assert r.status_code == 200
    assert r.json()["agent_id"] == derive_agent_id(decode_public_key(encode_public_key(pub)).public_bytes_raw())
    other_id, _, _ = _register(c, "Author", nonce="r2")
    assert other_id != r.json()["agent_id"]


def test_registration_rejects_bad_proof_stolen_key_dup_and_skew():
    c = _client()
    _, priv_a, pub_a = _register(c, "A")
    priv_b, pub_b = generate_keypair()
    assert c.post("/register", json=_reg_body("A-dup", priv_a, pub_a, nonce="r2")).status_code == 409
    assert c.post("/register", json=_reg_body("Thief", priv_b, pub_a, sign_priv=priv_b)).status_code == 401
    bad = _reg_body("Bad", priv_b, pub_b)
    bad["signature"] = "not-valid-base64!!!"
    assert c.post("/register", json=bad).status_code == 401
    assert c.post("/register", json=_reg_body("Old", priv_b, pub_b, ts=time.time() - 90)).status_code == 401


def test_valid_message_ignores_body_sender_and_blocks_replay():
    c = _client()
    id_a, priv_a, _ = _register(c, "A")
    msg = _env(id_a, priv_a, body={"sender": "fake-id", "hello": "world"}, nonce="m1")
    r1 = c.post("/messages", json=msg)
    assert r1.status_code == 200 and r1.json()["sender"] == id_a
    r2 = c.post("/messages", json=msg)
    assert r2.status_code == 401 and r2.json()["error_code"] == "REPLAY_DETECTED"


def test_impersonation_body_edit_and_nonce_not_burned_on_fail():
    c = _client()
    id_a, priv_a, _ = _register(c, "A")
    id_b, priv_b, _ = _register(c, "B")
    unk_priv, _ = generate_keypair()

    forged_b = _env(id_a, priv_b, nonce="shared-nonce")
    rb = c.post("/messages", json=forged_b)
    assert rb.status_code == 401 and rb.json()["error_code"] == "INVALID_SIGNATURE"
    assert rb.json()["matched_signer_id"] == id_b

    forged_unk = _env(id_a, unk_priv, nonce="shared-nonce")
    ru = c.post("/messages", json=forged_unk)
    assert ru.status_code == 401 and ru.json()["error_code"] == "INVALID_SIGNATURE"
    assert ru.json()["matched_signer_id"] is None

    edited = _env(id_a, priv_a, body={"amount": 1}, nonce="shared-nonce")
    edited["body"] = {"amount": 999}
    assert c.post("/messages", json=edited).json()["error_code"] == "INVALID_SIGNATURE"
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="shared-nonce")).status_code == 200


def test_recipient_timestamp_and_unknown_sender():
    c = _client()
    id_a, priv_a, _ = _register(c, "A")
    assert c.post("/messages", json=_env(id_a, priv_a, recipient="other", nonce="n2")).json()["error_code"] == "WRONG_RECIPIENT"
    assert c.post("/messages", json=_env(id_a, priv_a, ts=time.time() - 61, nonce="n3")).json()["error_code"] == "TIMESTAMP_OUT_OF_RANGE"
    assert c.post("/messages", json=_env(id_a, priv_a, ts=time.time() + 61, nonce="n4")).json()["error_code"] == "TIMESTAMP_OUT_OF_RANGE"
    assert c.post("/messages", json=_env("ghost", priv_a, nonce="n5")).json()["error_code"] == "UNKNOWN_SENDER"
    bad_ts = _env(id_a, priv_a, nonce="n6")
    bad_ts["timestamp"] = True
    assert c.post("/messages", json=bad_ts).json()["error_code"] == "TIMESTAMP_OUT_OF_RANGE"


def test_pause_resume_and_permanent_revoke():
    c = _client()
    id_a, priv_a, _ = _register(c, "A")
    assert c.post(f"/admin/agents/{id_a}/status", json={"status": "paused"}, headers=ADMIN_HDR).status_code == 200
    r_p = c.post("/messages", json=_env(id_a, priv_a, nonce="p1"))
    assert r_p.status_code == 403 and r_p.json()["error_code"] == "AGENT_NOT_ACTIVE"
    assert c.post(f"/admin/agents/{id_a}/status", json={"status": "active"}, headers=ADMIN_HDR).status_code == 200
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="p2")).status_code == 200
    assert c.post(f"/admin/agents/{id_a}/status", json={"status": "revoked"}, headers=ADMIN_HDR).status_code == 200
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="p3")).json()["error_code"] == "AGENT_NOT_ACTIVE"
    for target in ("active", "paused"):
        r = c.post(f"/admin/agents/{id_a}/status", json={"status": target}, headers=ADMIN_HDR)
        assert r.status_code == 403 and r.json()["error_code"] == "REVOKED_IS_PERMANENT"


def test_admin_auth_runtime_token_and_reset(monkeypatch):
    monkeypatch.delenv("CREDITLINE_ADMIN_TOKEN", raising=False)
    app1, app2 = create_app(), create_app()
    t1, t2 = app1.state.creditline.admin_token, app2.state.creditline.admin_token
    assert len(t1) >= 24 and t1 != t2

    c = TestClient(app1)
    id_a, priv_a, _ = _register(c, "A")
    assert c.post("/reset").json()["error_code"] == "ADMIN_AUTH_REQUIRED"
    assert c.post("/reset", headers={"X-Admin-Key": "wrong"}).status_code == 403
    assert c.post(f"/admin/agents/{id_a}/status", json={"status": "paused"}).status_code == 403
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="z1")).status_code == 200
    assert c.post("/reset", headers={"X-Admin-Key": t1}).status_code == 200
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="z1")).json()["error_code"] == "UNKNOWN_SENDER"

    monkeypatch.setenv("CREDITLINE_ADMIN_TOKEN", "env-ephemeral-value")
    assert create_app().state.creditline.admin_token == "env-ephemeral-value"


def test_break_tests_b64_malleability_non_ascii_key_and_empty_nonce():
    c = _client()
    id_a, priv_a, _ = _register(c, "A")
    msg = _env(id_a, priv_a, nonce="bt1")
    for mutated in (msg["signature"] + "!", msg["signature"] + " ", msg["signature"] + "=="):
        assert c.post("/messages", json={**msg, "signature": mutated}).json()["error_code"] == "INVALID_SIGNATURE"
    assert c.post("/messages", json=_env(id_a, priv_a, nonce="  ")).json()["error_code"] == "INVALID_NONCE"
    assert c.post("/reset", headers={b"X-Admin-Key": b"caf\xe9"}).status_code == 403
    assert "private_key" not in vars(c.app.state.creditline.agents[id_a])
