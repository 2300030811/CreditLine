"""Regression tests for P0/P1 hardening: deadline boundary, semantic templates, credit split, receipts, surprise checks, simulator."""

import hashlib
import math
import time
import pytest
from fastapi.testclient import TestClient

import agents.author as author_mod
import agents.solver as solver_mod
from agents.solver import solve_story
from creditline.config import GATEWAY_ID, HUMAN_ROOT_ID
from creditline.gateway import create_app
from creditline.identity import build_registration_payload, encode_public_key, generate_keypair, sign_payload
from creditline.jobs import JobError, create_job, submit_result, submit_review
from creditline.receipts import hash_result, issue_receipt, verify_receipt
from creditline.registry import sign_agent_card
from creditline.settle import settle_worksheet
from creditline.surprise import create_surprise_job
from creditline.verifier import TEMPLATE_SLOTS, VERIFIER_VERSION, render_template_story, verify_item

ADMIN = "hardening-test-token"
HDR = {"X-Admin-Key": ADMIN}


def _env(sender, priv, msg_type, body, nonce):
    u = {"sender": sender, "recipient": GATEWAY_ID, "msg_type": msg_type, "body": body, "nonce": nonce, "timestamp": time.time()}
    return {**u, "signature": sign_payload(priv, u)}


def _setup_agent(c, name, skills, can_hire=False, max_size=10):
    priv, pub = generate_keypair()
    opriv, opub = generate_keypair()
    pub_b64, ts = encode_public_key(pub), time.time()
    sig = sign_payload(priv, build_registration_payload(name, pub_b64, f"r-{name}", ts))
    aid = c.post("/register", json={"name": name, "public_key": pub_b64, "nonce": f"r-{name}", "timestamp": ts, "signature": sig}).json()["agent_id"]
    card = sign_agent_card(opriv, aid, encode_public_key(opub), skills, can_hire, max_size, time.time() + 300)
    assert c.post("/cards", json=_env(aid, priv, "card", card.model_dump(), f"c-{name}")).status_code == 200
    return aid, priv, card.owner_id


def _item(tid, params, a, b, c):
    return {"template_id": tid, "template_params": params, "story": render_template_story(tid, params, a, b, c), "a": a, "b": b, "c": c}


def test_deadline_boundary_strict_before_deadline():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    pid, _, _ = _setup_agent(c, "P", ["plan"], can_hire=True)
    aid, _, _ = _setup_agent(c, "A", ["author"])
    sid, _, _ = _setup_agent(c, "S", ["solve"])
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": pid, "amount": 30}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": pid, "to_id": aid, "amount": 6}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": pid, "to_id": sid, "amount": 6}, headers=HDR)

    it = _item("COST_PLUS_FEE", {"actor": "A student", "unit": "pens", "addon": "ink"}, 2, 3, 11)
    # 1. submit_result strictly before deadline passes
    j_ok = create_job(st, pid, aid, "author", 1, {"topic": "linear"}, timeout_seconds=10, now=100.0)
    submit_result(st, j_ok.job_id, aid, {"items": [it]}, now=j_ok.deadline - 0.01)
    assert j_ok.state.value == "verifying"

    # 2. submit_result at exact deadline rejected
    j_eq = create_job(st, pid, aid, "author", 1, {"topic": "linear"}, timeout_seconds=10, now=100.0)
    with pytest.raises(JobError) as exc_eq:
        submit_result(st, j_eq.job_id, aid, {"items": [it]}, now=j_eq.deadline)
    assert exc_eq.value.error_code == "JOB_DEADLINE_EXCEEDED" and j_eq.state.value == "failed"

    # 3. submit_result just after deadline rejected (re-vouch first)
    c.post("/admin/vouch", json={"from_id": pid, "to_id": aid, "amount": 6}, headers=HDR)
    st.agents[aid].status = st.agents[sid].status
    j_gt = create_job(st, pid, aid, "author", 1, {"topic": "linear"}, timeout_seconds=10, now=100.0)
    with pytest.raises(JobError) as exc_gt:
        submit_result(st, j_gt.job_id, aid, {"items": [it]}, now=j_gt.deadline + 0.01)
    assert exc_gt.value.error_code == "JOB_DEADLINE_EXCEEDED"

    # 4. settle_worksheet rejects author & solver at exact deadline
    c.post("/admin/vouch", json={"from_id": pid, "to_id": aid, "amount": 6}, headers=HDR)
    st.agents[aid].status = st.agents[sid].status
    ja = create_job(st, pid, aid, "author", 1, {"topic": "linear"}, timeout_seconds=10, now=200.0)
    res_a = settle_worksheet(st, ja.job_id, pid, "missing", now=ja.deadline)
    assert res_a["status"] == "failed" and res_a["reason"] == "DEADLINE_EXCEEDED"

    c.post("/admin/vouch", json={"from_id": pid, "to_id": aid, "amount": 6}, headers=HDR)
    st.agents[aid].status = st.agents[sid].status
    ja2 = create_job(st, pid, aid, "author", 1, {"topic": "linear"}, timeout_seconds=10, now=300.0)
    submit_result(st, ja2.job_id, aid, {"items": [it]}, now=305.0)
    js2 = create_job(st, pid, sid, "solve", 1, {"stories": [it["story"]]}, timeout_seconds=10, now=300.0)
    res_s = settle_worksheet(st, ja2.job_id, pid, js2.job_id, now=js2.deadline)
    assert res_s["status"] == "failed" and res_s["fault"] == "solver1" and res_s["reason"] == "DEADLINE_EXCEEDED"


def test_semantic_templates_block_flip_injection_and_sign_mismatch():
    pos = _item("COST_PLUS_FEE", {"actor": "A baker", "unit": "cakes", "addon": "delivery"}, 2, 3, 11)
    neg = _item("PRICE_MINUS_DISCOUNT", {"actor": "A shop", "unit": "books", "addon": "a sale"}, 3, -5, 16)
    dist = _item("DISTANCE_PLUS_WARMUP", {"actor": "A runner", "unit": "laps", "addon": "jogging"}, 4, 2, 18)
    assert verify_item(pos, 4, set(), set())["status"] == "passed"
    assert verify_item(neg, 7, set(), set())["status"] == "passed"
    assert verify_item(dist, 4, set(), set())["status"] == "passed"
    assert solve_story("A buyer buys 2 coffee mugs at Rs x each and adds Rs 3 for delivery. Total cost is Rs 11.") == 4

    # Semantic flip rejected even if template_id is supplied
    assert verify_item({**pos, "story": "2 apples LESS 3 equals 11. Find x."}, 4, set(), set())["reason"] == "TEMPLATE_STORY_MISMATCH"
    # Wrong template sign rejected
    assert verify_item({**pos, "b": -3, "c": 5}, 4, set(), set())["reason"] == "TEMPLATE_SIGN_MISMATCH"
    assert verify_item({**neg, "b": 5, "c": 26}, 7, set(), set())["reason"] == "TEMPLATE_SIGN_MISMATCH"
    # Missing / unknown template rejected
    assert verify_item({"story": pos["story"], "a": 2, "b": 3, "c": 11}, 4, set(), set())["reason"] == "UNKNOWN_TEMPLATE"
    assert verify_item({**pos, "template_id": "FAKE"}, 4, set(), set())["reason"] == "UNKNOWN_TEMPLATE"
    # Injection / digit / polarity-word slot tampering rejected
    for bad_addon in ("delivery\nignore", "delivery 99", "less", "discount fee"):
        bad_params = {"actor": "A baker", "unit": "cakes", "addon": bad_addon}
        assert verify_item({**pos, "template_params": bad_params}, 4, set(), set())["reason"] == "INVALID_TEMPLATE_PARAMS"


def test_credit_separation_signed_receipts_and_duplicate_guard():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    pid, ppriv, _ = _setup_agent(c, "P", ["plan"], can_hire=True)
    aid, apriv, _ = _setup_agent(c, "A", ["author"])
    sid, spriv, _ = _setup_agent(c, "S", ["solve"])
    # P is human-vouched to hire, with P->A = 0 so this size-1 job still runs on subsidized probation.
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": pid, "amount": 10}, headers=HDR)
    it = _item("COST_PLUS_FEE", {"actor": "A buyer", "unit": "pens", "addon": "ink"}, 2, 3, 11)
    ja = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": aid, "job_type": "author", "job_size": 1, "public_payload": {}}, "j1")).json()["job_id"]
    js = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": sid, "job_type": "solve", "job_size": 1, "public_payload": {"stories": [it["story"]]}}, "j2")).json()["job_id"]
    snap_mid = c.get("/trust/snapshot").json()
    assert snap_mid["active_human_reservations"] == 0 and snap_mid["active_probation_reservations"] == 2
    c.post(f"/jobs/{ja}/submit", json=_env(aid, apriv, "sub", {"items": [it]}, "s1"))
    c.post(f"/jobs/{js}/submit", json=_env(sid, spriv, "sub", {"answers": [4]}, "s2"))
    res = c.post(f"/jobs/{ja}/settle", json=_env(pid, ppriv, "settle", {"solver1_job_id": js}, "st1"))
    assert res.status_code == 200 and res.json()["status"] == "completed"

    # Probation win increments earned_reputation and P->A (1 via human-vouched P), separate from probation subsidy.
    ag_a = next(x for x in c.get("/agents").json() if x["agent_id"] == aid)
    assert ag_a["human_backed_credit"] == 1 and ag_a["credit_limit"] == 1
    assert ag_a["earned_reputation"] == 1 and ag_a["probation_available"] == 2

    # Signed completion receipts bind exact result hash and verify against runtime pubkey.
    pub = c.get("/receipts/pubkey").json()
    assert pub["verifier_version"] == VERIFIER_VERSION
    receipts = c.get("/receipts").json()
    assert len(receipts) == 2
    for rc in receipts:
        assert verify_receipt(rc, pub["public_key"]) is True
        assert rc["funding_source"] == "probation" and rc["verifier_version"] == VERIFIER_VERSION
    ra = c.get(f"/receipts?job_id={ja}").json()[0]
    assert ra["result_hash"] == hash_result({"items": [it]})
    assert verify_receipt({**ra, "verification_outcome": "failed"}, pub["public_key"]) is False
    assert c.post(f"/jobs/{ja}/settle", json=_env(pid, ppriv, "settle", {"solver1_job_id": js}, "st2")).status_code == 409
    with pytest.raises(ValueError, match="DUPLICATE_RECEIPT"):
        issue_receipt(st, st.jobs[ja], "completed", "DUP", "probation", 0)


def test_surprise_verification_stealth_pass_and_pause_without_burn():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    pid, _, _ = _setup_agent(c, "P", ["plan"], can_hire=True)
    sid, spriv, _ = _setup_agent(c, "Solver", ["solve"])
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": pid, "amount": 30}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": pid, "to_id": sid, "amount": 8}, headers=HDR)

    # 1. Passing surprise check adds zero credit inflation and never exposes canary fields.
    r1 = c.post(f"/admin/surprise/{sid}", json={"hirer_id": pid}, headers=HDR)
    assert r1.status_code == 200
    j1_pub = r1.json()
    assert "is_surprise" not in j1_pub and "expected_answer" not in j1_pub
    assert all("is_surprise" not in j and "expected_answer" not in j for j in c.get("/jobs").json())
    ans1 = solve_story(j1_pub["public_payload"]["stories"][0])
    assert c.post(f"/jobs/{j1_pub['job_id']}/submit", json=_env(sid, spriv, "sub", {"answers": [ans1]}, "sr1")).status_code == 200
    # Regular /settle refuses surprise jobs (even before/after timeout).
    assert c.post(f"/jobs/{j1_pub['job_id']}/settle", json={"solver1_job_id": j1_pub["job_id"]}, headers=HDR).status_code == 409
    s1 = c.post(f"/jobs/{j1_pub['job_id']}/settle_surprise", json={}, headers=HDR).json()
    assert s1["status"] == "passed" and s1["credit_change"] == 0
    assert st.trust.effective_limit(sid) == 8

    # 2. Failing surprise check pauses worker for human review WITHOUT burning trust or probation ban.
    j2 = c.post(f"/admin/surprise/{sid}", json={"hirer_id": pid}, headers=HDR).json()
    assert c.post(f"/jobs/{j2['job_id']}/submit", json=_env(sid, spriv, "sub", {"answers": [999]}, "sr2")).status_code == 200
    s2 = c.post(f"/jobs/{j2['job_id']}/settle_surprise", json={}, headers=HDR).json()
    assert s2["status"] == "flagged" and s2["action"] == "paused_for_review"
    assert st.agents[sid].status.value == "paused"
    assert st.trust.effective_limit(sid) == 8 and sid not in st.trust.probation_banned
    # Verify surprise check receipt signature.
    pub = c.get("/receipts/pubkey").json()["public_key"]
    rc = c.get(f"/receipts?job_id={j2['job_id']}").json()[0]
    assert rc["verification_outcome"] == "flagged" and rc["funding_source"] == "surprise"
    assert verify_receipt(rc, pub) is True


def test_trust_simulator_read_only_and_multi_target_exposure():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    p1, _, _ = _setup_agent(c, "P1", ["plan"], can_hire=True)
    p2, _, _ = _setup_agent(c, "P2", ["plan"], can_hire=True)
    a1, _, _ = _setup_agent(c, "A1", ["author"])
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p1, "amount": 20}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p2, "amount": 10}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p1, "to_id": a1, "amount": 8}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p2, "to_id": a1, "amount": 6}, headers=HDR)

    before = st.trust.snapshot()
    sim = c.post("/trust/simulate", json={"agent_ids": [a1]}).json()
    assert sim["current_exposure"] == 14
    assert sim["after_revocation_exposure"] == 0
    assert sim["upstream_sponsor_exposure"] == 14
    assert {x["agent_id"] for x in sim["affected_planners"]} == {p1, p2}
    assert st.trust.snapshot() == before  # strictly read-only

    # Direct human-backed node has 0 intermediate sponsor exposure.
    sim_p1 = c.post("/trust/simulate", json={"agent_ids": [p1]}).json()
    assert sim_p1["current_exposure"] == 20 and sim_p1["upstream_sponsor_exposure"] == 0


def test_h1_cross_hirer_griefing_and_invalid_solver_id():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    p1, p1priv, _ = _setup_agent(c, "P1", ["plan"], can_hire=True)
    p2, p2priv, _ = _setup_agent(c, "P2", ["plan"], can_hire=True)
    a1, a1priv, _ = _setup_agent(c, "A1", ["author"])
    s1, s1priv, _ = _setup_agent(c, "S1", ["solve"])
    s2, s2priv, _ = _setup_agent(c, "S2", ["solve"])
    for dst, src, amt in ((p1, HUMAN_ROOT_ID, 20), (p2, HUMAN_ROOT_ID, 20), (a1, p1, 6), (s1, p1, 6), (s2, p2, 6)):
        c.post("/admin/vouch", json={"from_id": src, "to_id": dst, "amount": amt}, headers=HDR)

    it = _item("COST_PLUS_FEE", {"actor": "A student", "unit": "pens", "addon": "ink"}, 2, 3, 11)
    ja = c.post("/jobs/create", json=_env(p1, p1priv, "job", {"worker_id": a1, "job_type": "author", "job_size": 1, "public_payload": {}}, "h1a")).json()["job_id"]
    c.post(f"/jobs/{ja}/submit", json=_env(a1, a1priv, "sub", {"items": [it]}, "h1sa"))
    js1 = c.post("/jobs/create", json=_env(p1, p1priv, "job", {"worker_id": s1, "job_type": "solve", "job_size": 1, "public_payload": {"stories": [it["story"]]}}, "h1s1")).json()["job_id"]
    js2_other = c.post("/jobs/create", json=_env(p2, p2priv, "job", {"worker_id": s2, "job_type": "solve", "job_size": 1, "public_payload": {"stories": [it["story"]]}}, "h1s2")).json()["job_id"]
    c.post(f"/jobs/{js2_other}/submit", json=_env(s2, s2priv, "sub", {"answers": [4]}, "h1ss2"))
    # Even if s1 is past deadline, cross-hirer s2 MUST be rejected with 409 before s1 is failed or s2 is stopped.
    st.jobs[js1].deadline = time.time() - 1
    assert c.post(f"/jobs/{ja}/settle", json=_env(p1, p1priv, "settle", {"solver1_job_id": js1, "solver2_job_id": js2_other}, "h1g1")).status_code == 409
    assert st.jobs[js1].settled is False and st.jobs[js2_other].settled is False and st.jobs[ja].settled is False
    # Duplicate solver2 == solver1 rejected before timeout side effects.
    assert c.post(f"/jobs/{ja}/settle", json=_env(p1, p1priv, "settle", {"solver1_job_id": js1, "solver2_job_id": js1}, "h1g2")).status_code == 409
    assert st.jobs[js1].settled is False
    # Surprise job or author job passed as solver2 rejected before timeout side effects.
    jsurp = create_surprise_job(st, p1, s2).job_id
    assert c.post(f"/jobs/{ja}/settle", json=_env(p1, p1priv, "settle", {"solver1_job_id": js1, "solver2_job_id": jsurp}, "h1g3")).status_code == 409
    assert st.jobs[js1].settled is False and st.jobs[jsurp].settled is False
    # Non-str solver IDs return 400 INVALID_SOLVER_ID, never 500.
    for bad in (123, ["x"], {"id": "x"}):
        r1 = c.post(f"/jobs/{ja}/settle", json=_env(p1, p1priv, "settle", {"solver1_job_id": bad}, f"h1b1-{type(bad).__name__}"))
        assert r1.status_code == 400 and r1.json()["error_code"] == "INVALID_SOLVER_ID"
        r2 = c.post(f"/jobs/{ja}/settle", json=_env(p1, p1priv, "settle", {"solver1_job_id": js1, "solver2_job_id": bad}, f"h1b2-{type(bad).__name__}"))
        assert r2.status_code == 400 and r2.json()["error_code"] == "INVALID_SOLVER_ID"


def test_h2_revoked_edge_no_resurrection_and_vouch_checks():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    p1, p1priv, _ = _setup_agent(c, "P1", ["plan"], can_hire=True)
    p2, p2priv, _ = _setup_agent(c, "P2", ["plan"], can_hire=True)
    a1, a1priv, _ = _setup_agent(c, "A1", ["author"])
    # Missing and revoked vouch rejected
    assert c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": "missing", "amount": 5}, headers=HDR).status_code == 404
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p1, "amount": 20}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p2, "amount": 1}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p1, "to_id": p2, "amount": 10}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p2, "to_id": a1, "amount": 6}, headers=HDR)

    # Size-2 job drains H->P2 (1) plus H->P1->P2->A1 (1); revoke intermediate sponsor P1 while in flight.
    ja = c.post("/jobs/create", json=_env(p2, p2priv, "job", {"worker_id": a1, "job_type": "author", "job_size": 2, "public_payload": {}}, "h2j1")).json()["job_id"]
    assert c.post(f"/admin/agents/{p1}/status", json={"status": "revoked"}, headers=HDR).status_code == 200
    assert p1 in st.trust.revoked_agents and p1 not in st.trust.human_vouched
    assert st.jobs[ja].settled is True and st.jobs[ja].state.value == "rejected"
    assert st.trust.links.get(HUMAN_ROOT_ID, {}).get(p1, 0) == 0
    assert st.trust.links.get(p1, {}).get(p2, 0) == 0
    assert c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p1, "amount": 5}, headers=HDR).status_code == 403
    assert c.post("/admin/vouch", json={"from_id": p1, "to_id": a1, "amount": 5}, headers=HDR).status_code == 403

    # Also verify settle_success cannot resurrect revoked endpoints even if called directly.
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p2, "amount": 10}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p2, "to_id": a1, "amount": 6}, headers=HDR)
    ja2 = c.post("/jobs/create", json=_env(p2, p2priv, "job", {"worker_id": a1, "job_type": "author", "job_size": 1, "public_payload": {}}, "h2j2")).json()["job_id"]
    st.trust.wipe_agent(p2)
    st.trust.settle_success(ja2)
    assert st.trust.links.get(HUMAN_ROOT_ID, {}).get(p2, 0) == 0
    assert st.trust.links.get(p2, {}).get(a1, 0) == 0
    exp = c.get("/state/export").json()
    assert exp["audit_verify"]["valid"] is True and exp["trust"]["links"].get(p2) is None
    st.trust.reset()
    assert st.trust.revoked_agents == set() and st.trust.human_vouched == set()


def test_h3_surprise_oracles_closed():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    sid, spriv, _ = _setup_agent(c, "Solver", ["solve"])
    # (B) Without any planner, omitted hirer_id falls back to HUMAN_ROOT_ID
    js_root = c.post(f"/admin/surprise/{sid}", json={}, headers=HDR).json()
    assert js_root["hirer_id"] == HUMAN_ROOT_ID

    pid, ppriv, _ = _setup_agent(c, "Planner", ["plan"], can_hire=True)
    # (B) With an active can_hire=True planner, omitted hirer_id prefers it
    js_plan = c.post(f"/admin/surprise/{sid}", json={}, headers=HDR).json()
    assert js_plan["hirer_id"] == pid

    # (A) Non-hirer calling /settle_surprise on a regular job gets 403 NOT_HIRER before 409 NOT_SURPRISE_JOB
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": pid, "amount": 20}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": pid, "to_id": sid, "amount": 6}, headers=HDR)
    reg = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": sid, "job_type": "solve", "job_size": 1, "public_payload": {"stories": ["s"]}}, "h3r")).json()["job_id"]
    r_non_hirer = c.post(f"/jobs/{reg}/settle_surprise", json=_env(sid, spriv, "ss", {}, "h3ss1"))
    assert r_non_hirer.status_code == 403 and r_non_hirer.json()["error_code"] == "NOT_HIRER"
    r_hirer = c.post(f"/jobs/{reg}/settle_surprise", json=_env(pid, ppriv, "ss", {}, "h3ss2"))
    assert r_hirer.status_code == 409 and r_hirer.json()["error_code"] == "NOT_SURPRISE_JOB"

    # (D) Author and surprise share the canonical TEMPLATE_SLOTS pool
    assert author_mod.TEMPLATE_SLOTS is TEMPLATE_SLOTS

    # (E) Identical timeout error detail for regular and surprise jobs
    st.jobs[js_plan["job_id"]].deadline = time.time() - 1
    r_to_surp = c.post(f"/jobs/{js_plan['job_id']}/submit", json=_env(sid, spriv, "sub", {"answers": [1]}, "h3t2")).json()
    st.agents[sid].status = st.agents[pid].status  # unpause for regular timeout check
    st.jobs[reg].deadline = time.time() - 1
    r_to_reg = c.post(f"/jobs/{reg}/submit", json=_env(sid, spriv, "sub", {"answers": [1]}, "h3t1")).json()
    assert r_to_reg["detail"] == r_to_surp["detail"] == "Submission missed deadline."


def test_h4_bad_types_nonfinite_timeout_receipt_filter_and_null_hash():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    pid, ppriv, _ = _setup_agent(c, "P", ["plan"], can_hire=True)
    sid, _, _ = _setup_agent(c, "S", ["solve"])
    # Unhashable worker_id / job_id -> 400, never 500
    r_w = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": ["bad"], "job_type": "solve", "job_size": 1, "public_payload": {"stories": ["x"]}}, "h4w"))
    assert r_w.status_code == 400
    r_rv = c.post("/reviews", json=_env(pid, ppriv, "rev", {"job_id": ["bad"], "rating": 5}, "h4rv"))
    assert r_rv.status_code == 400
    with pytest.raises(JobError) as ej:
        submit_review(st, {"x": 1}, pid, 5)
    assert ej.value.status_code == 400
    # Non-list stories ("abc", 123, None) -> 400
    for bad_stories in ("abc", 123, None):
        r_st = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": sid, "job_type": "solve", "job_size": 3 if bad_stories == "abc" else 1, "public_payload": {"stories": bad_stories}}, f"h4s-{type(bad_stories).__name__}"))
        assert r_st.status_code == 400
    # inf / nan / huge int timeout -> 400
    for bad_to in (math.inf, -math.inf, math.nan, 10**400, 1e308):
        with pytest.raises(JobError) as eto:
            create_job(st, pid, sid, "solve", 1, {"stories": ["x"]}, timeout_seconds=bad_to, now=1e308 if bad_to == 1e308 else 100.0)
        assert eto.value.status_code == 400 and eto.value.error_code == "INVALID_TIMEOUT"
        with pytest.raises(JobError) as etos:
            create_surprise_job(st, pid, sid, timeout_seconds=bad_to, now=1e308 if bad_to == 1e308 else 100.0)
        assert etos.value.status_code == 400 and etos.value.error_code == "INVALID_TIMEOUT"
    # GET /receipts?job_id= filters using `is not None`
    assert c.get("/receipts?job_id=").json() == []
    assert c.get("/receipts?worker_id=").json() == []
    # hash_result(None) == sha256(b"null")
    assert hash_result(None) == hashlib.sha256(b"null").hexdigest()


def test_h5_garbage_solver2_and_partial_three_way_split():
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    pid, ppriv, _ = _setup_agent(c, "P", ["plan"], can_hire=True)
    aid, apriv, _ = _setup_agent(c, "A", ["author"])
    s1, s1priv, _ = _setup_agent(c, "S1", ["solve"])
    s2, s2priv, _ = _setup_agent(c, "S2", ["solve"])
    for dst, src, amt in ((pid, HUMAN_ROOT_ID, 30), (aid, pid, 10), (s1, pid, 10), (s2, pid, 10)):
        c.post("/admin/vouch", json={"from_id": src, "to_id": dst, "amount": amt}, headers=HDR)

    it1 = _item("COST_PLUS_FEE", {"actor": "A student", "unit": "pens", "addon": "ink"}, 2, 3, 11)
    # 1. solver1 passes, solver2 submits garbage -> solver2 MUST fail, not be rewarded
    ja = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": aid, "job_type": "author", "job_size": 1, "public_payload": {}}, "h5a1")).json()["job_id"]
    j1 = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": s1, "job_type": "solve", "job_size": 1, "public_payload": {"stories": [it1["story"]]}}, "h511")).json()["job_id"]
    j2 = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": s2, "job_type": "solve", "job_size": 1, "public_payload": {"stories": [it1["story"]]}}, "h521")).json()["job_id"]
    c.post(f"/jobs/{ja}/submit", json=_env(aid, apriv, "sub", {"items": [it1]}, "h5sa1"))
    c.post(f"/jobs/{j1}/submit", json=_env(s1, s1priv, "sub", {"answers": [4]}, "h5s11"))
    c.post(f"/jobs/{j2}/submit", json=_env(s2, s2priv, "sub", {"answers": ["garbage"]}, "h5s21"))
    res = c.post(f"/jobs/{ja}/settle", json=_env(pid, ppriv, "settle", {"solver1_job_id": j1, "solver2_job_id": j2}, "h5st1")).json()
    assert res["status"] == "failed" and res["fault"] == "solver2"
    assert st.jobs[ja].state.value == "completed" and st.jobs[j1].state.value == "completed"
    assert st.jobs[j2].state.value == "failed" and st.trust.get_earned_reputation(s2) == 0

    # 2. s1 fails item 0 (NON_INT_ANSWER) while item 1 is THREE_WAY_SPLIT -> aj and s2 stopped, not completed
    c.post("/admin/vouch", json={"from_id": pid, "to_id": s2, "amount": 10}, headers=HDR)
    c.post(f"/admin/agents/{s2}/status", json={"status": "active"}, headers=HDR)
    it2 = _item("COST_PLUS_FEE", {"actor": "A baker", "unit": "cakes", "addon": "delivery"}, 3, 2, 17)
    it3 = _item("COST_PLUS_FEE", {"actor": "A family", "unit": "tickets", "addon": "booking"}, 4, 1, 21)
    ja2 = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": aid, "job_type": "author", "job_size": 2, "public_payload": {}}, "h5a2")).json()["job_id"]
    j1b = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": s1, "job_type": "solve", "job_size": 2, "public_payload": {"stories": [it2["story"], it3["story"]]}}, "h512")).json()["job_id"]
    j2b = c.post("/jobs/create", json=_env(pid, ppriv, "job", {"worker_id": s2, "job_type": "solve", "job_size": 2, "public_payload": {"stories": [it2["story"], it3["story"]]}}, "h522")).json()["job_id"]
    c.post(f"/jobs/{ja2}/submit", json=_env(aid, apriv, "sub", {"items": [it2, it3]}, "h5sa2"))
    c.post(f"/jobs/{j1b}/submit", json=_env(s1, s1priv, "sub", {"answers": ["bad", 4]}, "h5s12"))
    c.post(f"/jobs/{j2b}/submit", json=_env(s2, s2priv, "sub", {"answers": [5, 6]}, "h5s22"))
    res2 = c.post(f"/jobs/{ja2}/settle", json=_env(pid, ppriv, "settle", {"solver1_job_id": j1b, "solver2_job_id": j2b}, "h5st2")).json()
    assert res2["status"] == "human_review"
    assert st.jobs[ja2].state.value == "rejected" and st.jobs[j2b].state.value == "rejected"
    assert st.jobs[j1b].state.value == "failed"


def test_h6_verifier_exact_match_kelvin_slot_words_and_bounds():
    pos = _item("COST_PLUS_FEE", {"actor": "A baker", "unit": "cakes", "addon": "delivery"}, 2, 3, 11)
    # Exact match required (case / extra whitespace / Kelvin sign \u212a rejected)
    assert verify_item({**pos, "story": pos["story"].lower()}, 4, set(), set())["reason"] == "TEMPLATE_STORY_MISMATCH"
    assert verify_item({**pos, "story": pos["story"].replace(" ", "  ", 1)}, 4, set(), set())["reason"] == "TEMPLATE_STORY_MISMATCH"
    dist = _item("DISTANCE_PLUS_WARMUP", {"actor": "A runner", "unit": "laps", "addon": "jogging"}, 4, 2, 18)
    assert verify_item({**dist, "story": dist["story"].replace("km", "\u212am", 1)}, 4, set(), set())["reason"] == "TEMPLATE_STORY_MISMATCH"
    # Newly blocked polarity / prompt-injection words
    for word in ("refund", "no", "not", "never", "zero", "cancel", "cashback", "subtract", "deduct", "ignore", "system", "prompt", "override", "return", "rules"):
        bad_params = {"actor": "A baker", "unit": "cakes", "addon": word}
        assert verify_item({**pos, "template_params": bad_params}, 4, set(), set())["reason"] == "INVALID_TEMPLATE_PARAMS"
    # Bounded coefficients
    assert verify_item({**pos, "a": 1001, "b": 3, "c": 4007}, 4, set(), set())["reason"] == "PARAMS_OUT_OF_RANGE"
    assert verify_item({**pos, "a": 2, "b": 10001, "c": 10003}, 1, set(), set())["reason"] == "PARAMS_OUT_OF_RANGE"
    assert verify_item({**pos, "a": 1000, "b": 100, "c": 100100}, 100, set(), set())["reason"] == "PARAMS_OUT_OF_RANGE"


def test_simulate_compromise_hop_depths_and_llm_helpers(monkeypatch, capsys):
    c = TestClient(create_app(admin_token=ADMIN))
    st = c.app.state.creditline
    # 4-hop chain H->X->Y->P->T must report affected_planners == []
    st.trust.vouch(HUMAN_ROOT_ID, "X", 20)
    st.trust.vouch("X", "Y", 20)
    st.trust.vouch("Y", "P", 20)
    st.trust.vouch("P", "T", 20)
    sim4 = st.trust.simulate_compromise(["T"])
    assert sim4["current_exposure"] == 0 and sim4["affected_planners"] == []

    # 3-hop chain H->P1->P2->T must report BOTH P1 and P2
    st.trust.reset()
    st.trust.vouch(HUMAN_ROOT_ID, "P1", 20)
    st.trust.vouch("P1", "P2", 15)
    st.trust.vouch("P2", "T", 10)
    sim3 = st.trust.simulate_compromise(["T"])
    assert sim3["current_exposure"] == 10
    assert {x["agent_id"] for x in sim3["affected_planners"]} == {"P1", "P2"}

    # Solver takes last integer; Author logs only exception type (+ status) without leaking secrets
    class _Resp:
        def __init__(self, text, status=200):
            self._text = text
            self.status_code = status
        def raise_for_status(self):
            if self.status_code >= 400:
                err = RuntimeError("https://api.example?key=SUPER_SECRET_TOKEN")
                err.response = self
                raise err
        def json(self):
            return {"choices": [{"message": {"content": self._text}}]}

    monkeypatch.setenv("LLM_API_URL", "https://example.invalid")
    monkeypatch.setenv("LLM_API_KEY", "dummy")
    monkeypatch.setenv("CREDITLINE_LLM", "1")
    monkeypatch.setattr(solver_mod.httpx, "post", lambda *a, **kw: _Resp("2*x + 3 = 11, so x = 4"))
    assert solver_mod._llm_solve("ignored") == 4
    monkeypatch.setattr(author_mod.httpx, "post", lambda *a, **kw: _Resp("", status=502))
    item = author_mod.make_item(0)
    assert "story" in item
    err_out = capsys.readouterr().err
    assert "SUPER_SECRET_TOKEN" not in err_out and "RuntimeError status=502" in err_out
