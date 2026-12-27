import time
from fastapi.testclient import TestClient

from creditline.config import CHALLENGE_TTL_SECONDS, GATEWAY_ID
from creditline.gateway import create_app
from creditline.identity import build_registration_payload, encode_public_key, generate_keypair, sign_payload
from creditline.registry import discover_partner, sign_agent_card, sign_challenge

ADMIN = "phase2-test-token"
ADMIN_HDR = {"X-Admin-Key": ADMIN}


def _env(sender, priv, msg_type, body, nonce):
    u = {"sender": sender, "recipient": GATEWAY_ID, "msg_type": msg_type, "body": body, "nonce": nonce, "timestamp": time.time()}
    return {**u, "signature": sign_payload(priv, u)}


def _reg(c, name, nonce="r1"):
    priv, pub = generate_keypair()
    pub_b64, ts = encode_public_key(pub), time.time()
    sig = sign_payload(priv, build_registration_payload(name, pub_b64, nonce, ts))
    r = c.post("/register", json={"name": name, "public_key": pub_b64, "nonce": nonce, "timestamp": ts, "signature": sig})
    assert r.status_code == 200
    return r.json()["agent_id"], priv, pub


def _publish(c, aid, priv, owner_priv, owner_pub, skills, can_hire=False, max_size=10, ttl=300, nonce="c1"):
    card = sign_agent_card(owner_priv, aid, encode_public_key(owner_pub), skills, can_hire, max_size, time.time() + ttl)
    return c.post("/cards", json=_env(aid, priv, "card", card.model_dump(), nonce=nonce)), card


def _chal_resp(c, req_id, req_priv, cands, nonce="ch1"):
    r = c.post("/challenges", json=_env(req_id, req_priv, "challenges", {"candidate_ids": list(cands)}, nonce=nonce))
    assert r.status_code == 200, r.text
    chals = r.json()["challenges"]
    return {
        cid: {"challenge_nonce": chals[cid]["challenge_nonce"],
              "signature": sign_challenge(cpriv, cid, chals[cid]["challenge_nonce"], chals[cid]["issued_at"])}
        for cid, cpriv in cands.items()
    }


def test_card_dual_verification_and_expiry():
    c = TestClient(create_app(admin_token=ADMIN))
    id_a, priv_a, _ = _reg(c, "A")
    id_b, priv_b, _ = _reg(c, "B")
    opriv, opub = generate_keypair()
    opriv2, _ = generate_keypair()

    r_ok, card = _publish(c, id_a, priv_a, opriv, opub, ["author"], can_hire=False, max_size=4)
    assert r_ok.status_code == 200
    bad_owner = card.model_copy(update={"owner_signature": sign_payload(opriv2, {k: v for k, v in card.model_dump().items() if k != "owner_signature"})})
    assert c.post("/cards", json=_env(id_a, priv_a, "card", bad_owner.model_dump(), nonce="c2")).status_code == 403
    assert c.post("/cards", json=_env(id_b, priv_b, "card", card.model_dump(), nonce="c3")).status_code == 403
    r_exp, _ = _publish(c, id_b, priv_b, opriv, opub, ["author"], max_size=4, ttl=-10, nonce="c4")
    assert r_exp.status_code == 403 and r_exp.json()["error_code"] == "CARD_EXPIRED"


def test_discover_requires_can_hire_and_single_use_challenge():
    c = TestClient(create_app(admin_token=ADMIN))
    id_p, priv_p, _ = _reg(c, "Planner")
    id_w, priv_w, _ = _reg(c, "Worker")
    op1, opu1 = generate_keypair()
    op2, opu2 = generate_keypair()
    _publish(c, id_p, priv_p, op1, opu1, ["plan"], can_hire=True, max_size=10)
    _publish(c, id_w, priv_w, op2, opu2, ["solve"], can_hire=False, max_size=10)

    r_no = c.post("/discover", json=_env(id_w, priv_w, "discover", {"required_skill": "solve", "requested_size": 2}, nonce="d0"))
    assert r_no.status_code == 403 and r_no.json()["error_code"] == "NOT_AUTHORIZED_TO_HIRE"

    resp = _chal_resp(c, id_p, priv_p, {id_w: priv_w})
    r1 = c.post("/discover", json=_env(id_p, priv_p, "discover",
                {"required_skill": "solve", "requested_size": 2, "challenge_responses": resp}, nonce="d1"))
    assert r1.status_code == 200 and r1.json()["selected_agent_id"] == id_w
    # Reusing same challenge nonce fails FAILED_LIVE_CHALLENGE (single-use).
    r2 = c.post("/discover", json=_env(id_p, priv_p, "discover",
                {"required_skill": "solve", "requested_size": 2, "challenge_responses": resp}, nonce="d2"))
    assert r2.json()["selected_agent_id"] is None
    log = {e["agent_id"]: e["reason"] for e in r2.json()["candidates_log"]}
    assert log[id_w] == "FAILED_LIVE_CHALLENGE"


def test_discovery_all_rejection_reasons_and_ranking():
    c = TestClient(create_app(admin_token=ADMIN))
    op_p, opu_p = generate_keypair()
    op_x, opu_x = generate_keypair()
    op_ok, opu_ok = generate_keypair()

    id_p, priv_p, _ = _reg(c, "Planner")
    id_nocard, _, _ = _reg(c, "NoCard")
    id_noskill, priv_ns, _ = _reg(c, "NoSkill")
    id_paused, priv_pa, _ = _reg(c, "Paused")
    id_same, priv_sa, _ = _reg(c, "SameOwner")
    id_small, priv_sm, _ = _reg(c, "Small")
    id_badch, priv_bc, _ = _reg(c, "BadChal")
    id_low, priv_lo, _ = _reg(c, "LowTrust")
    id_high, priv_hi, _ = _reg(c, "HighTrust")
    id_exp, priv_ex, _ = _reg(c, "Expired")

    _publish(c, id_p, priv_p, op_p, opu_p, ["author"], can_hire=True, max_size=10)
    _publish(c, id_noskill, priv_ns, op_ok, opu_ok, ["solve"], max_size=10)
    _publish(c, id_paused, priv_pa, op_ok, opu_ok, ["author"], max_size=10)
    c.post(f"/admin/agents/{id_paused}/status", json={"status": "paused"}, headers=ADMIN_HDR)
    _publish(c, id_same, priv_sa, op_x, opu_x, ["author"], max_size=10)
    _publish(c, id_small, priv_sm, op_ok, opu_ok, ["author"], max_size=2)
    _publish(c, id_badch, priv_bc, op_ok, opu_ok, ["author"], max_size=10)
    _publish(c, id_low, priv_lo, op_ok, opu_ok, ["author"], max_size=10)
    _publish(c, id_high, priv_hi, op_ok, opu_ok, ["author"], max_size=10)
    _publish(c, id_exp, priv_ex, op_ok, opu_ok, ["author"], max_size=10, ttl=1)

    st = c.app.state.creditline
    card_exp = st.cards[id_exp]
    same_owner_id = st.cards[id_same].owner_id
    now = time.time() + 5  # card_exp expired, others valid
    trust = {id_low: 4, id_high: 8}
    ch_ok = {id_low, id_high}
    res = discover_partner(
        id_p, "author", 4, st.agents, st.cards,
        trust_fn=lambda _r, a: trust.get(a, 0), probation_fn=lambda _a, _s: False,
        challenge_fn=lambda a: a in ch_ok, exclude_owner_ids={same_owner_id}, now=now,
    )
    assert res["selected_agent_id"] == id_high and res["mode"] == "trusted"
    reasons = {e["agent_id"]: e["reason"] for e in res["candidates_log"]}
    want = {id_nocard: "MISSING_CARD", id_noskill: "MISSING_SKILL", id_paused: "NOT_ACTIVE",
            id_p: "SELF_HIRE_FORBIDDEN", id_same: "SAME_OWNER_CONFLICT", id_exp: "CARD_EXPIRED",
            id_small: "EXCEEDS_CARD_MAX_JOB_SIZE", id_badch: "FAILED_LIVE_CHALLENGE"}
    for aid, code in want.items():
        assert reasons[aid] == code
    assert card_exp.expires_at < now


def test_expired_challenge_and_probation_fallback():
    c = TestClient(create_app(admin_token=ADMIN))
    id_p, priv_p, _ = _reg(c, "Planner"); id_w, priv_w, _ = _reg(c, "Stranger")
    op1, opu1 = generate_keypair(); op2, opu2 = generate_keypair()
    _publish(c, id_p, priv_p, op1, opu1, ["plan"], can_hire=True, max_size=10)
    _publish(c, id_w, priv_w, op2, opu2, ["solve"], max_size=10)
    st = c.app.state.creditline
    ch = st.challenges.issue(id_p, [id_w], now=time.time() - CHALLENGE_TTL_SECONDS - 1)[id_w]
    sig = sign_challenge(priv_w, id_w, ch["challenge_nonce"], ch["issued_at"])
    r = c.post("/discover", json=_env(id_p, priv_p, "discover", {
        "required_skill": "solve", "requested_size": 2,
        "challenge_responses": {id_w: {"challenge_nonce": ch["challenge_nonce"], "signature": sig}},
    }, nonce="de1"))
    assert r.json()["selected_agent_id"] is None
    assert {e["agent_id"]: e["reason"] for e in r.json()["candidates_log"]}[id_w] == "FAILED_LIVE_CHALLENGE"
    res_prob = discover_partner(id_p, "solve", 2, st.agents, st.cards, lambda _r, _a: 0, lambda _a, s: s <= 2, lambda _a: True)
    assert res_prob["selected_agent_id"] == id_w and res_prob["mode"] == "probation" and len(c.get("/agents").json()) == 2
