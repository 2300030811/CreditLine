"""Honest residual limits: attacks that DO get through CreditLine (and semantic flip now blocked)."""

from agents.base import AgentClient
from creditline.audit import AuditLedger
from creditline.config import HUMAN_ROOT_ID
from creditline.verifier import render_template_story


def _lim(client, aid: str) -> int:
    return next(a["credit_limit"] for a in client.get("/agents").json() if a["agent_id"] == aid)


def run(client, hdr: dict) -> list[dict]:
    rows = []
    # 1. Stolen private key passes cryptographic verification until human clicks Revoke.
    client.post("/reset", headers=hdr).raise_for_status()
    victim = AgentClient("Victim", client); victim.register(); victim.publish_card(["author"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": victim.agent_id, "amount": 8}, headers=hdr)
    r1 = client.post("/messages", json=victim.sign_envelope("ping", {"by": "thief"}, priv=victim.priv))
    client.post(f"/admin/agents/{victim.agent_id}/status", json={"status": "revoked"}, headers=hdr)
    r1_after = client.post("/messages", json=victim.sign_envelope("ping", {"by": "thief"}, priv=victim.priv))
    rows.append({"attack": "GETS THROUGH: Stolen private key", "response": f"{r1.status_code} accepted until Revoke ({r1_after.status_code})",
                 "victim": f"8->{_lim(client, victim.agent_id)} (revoked)", "attacker": "uses victim key", "sponsor": "n/a"})

    # 2. Previously accepted semantic flip ("2 apples LESS 3 equals 11" with b=+3) is NOW BLOCKED by cl-ver-2.
    client.post("/reset", headers=hdr).raise_for_status()
    p = AgentClient("Planner", client); p.register(); p.publish_card(["plan"], can_hire=True, max_job_size=10)
    a = AgentClient("FlipA", client); a.register(); a.publish_card(["author"], max_job_size=10)
    s = AgentClient("FlipS", client); s.register(); s.publish_card(["solve"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p.agent_id, "amount": 30}, headers=hdr)
    bad_semantic = {
        "template_id": "COST_PLUS_FEE",
        "template_params": {"actor": "A buyer", "unit": "apples", "addon": "packing"},
        "story": "2 apples LESS 3 equals 11. Find x.",
        "a": 2, "b": 3, "c": 11,
    }
    aj_b = p.create_job(a.agent_id, "author", 1, {"topic": "linear"}).json()
    a.submit_job(aj_b["job_id"], {"items": [bad_semantic]})
    sj_b = p.create_job(s.agent_id, "solve", 1, {"stories": [bad_semantic["story"]]}).json()
    s.submit_job(sj_b["job_id"], {"answers": [4]})
    res_b = p.settle_job(aj_b["job_id"], sj_b["job_id"]).json()
    rows.append({"attack": "NOW BLOCKED (cl-ver-2): Semantic flip LESS vs +b",
                 "response": f"{res_b['status']} {res_b['results'][0]['reason']}",
                 "victim": "n/a", "attacker": f"0->{_lim(client, a.agent_id)} (paused)", "sponsor": "30->30"})

    # 3. Colluding Author + Solver with two attacker-created owner keys still pass on a VALID template.
    client.post("/reset", headers=hdr).raise_for_status()
    p = AgentClient("Planner", client); p.register(); p.publish_card(["plan"], can_hire=True, max_job_size=10)
    a = AgentClient("ColludeA", client); a.register(); a.publish_card(["author"], max_job_size=10)
    s = AgentClient("ColludeS", client); s.register(); s.publish_card(["solve"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p.agent_id, "amount": 30}, headers=hdr)
    t_params = {"actor": "A buyer", "unit": "apples", "addon": "packing"}
    valid_item = {
        "template_id": "COST_PLUS_FEE",
        "template_params": t_params,
        "story": render_template_story("COST_PLUS_FEE", t_params, 2, 3, 11),
        "a": 2, "b": 3, "c": 11,
    }
    aj = p.create_job(a.agent_id, "author", 1, {"topic": "linear"}).json(); a.submit_job(aj["job_id"], {"items": [valid_item]})
    sj = p.create_job(s.agent_id, "solve", 1, {"stories": [valid_item["story"]]}).json(); s.submit_job(sj["job_id"], {"answers": [4]})
    res2 = p.settle_job(aj["job_id"], sj["job_id"]).json()
    rows.append({"attack": "GETS THROUGH: Colluding distinct-key owners",
                 "response": f"{res2['status']} (valid template; keys != humans)",
                 "victim": "n/a", "attacker": f"0->{_lim(client, a.agent_id)}", "sponsor": "30->30"})

    # 4. Valid but pedagogically dull question using a legitimate template passes deterministic rules.
    d_params = {"actor": "A person", "unit": "boxes", "addon": "a box"}
    dull = {
        "template_id": "COST_PLUS_FEE",
        "template_params": d_params,
        "story": render_template_story("COST_PLUS_FEE", d_params, 1, 2, 3),
        "a": 1, "b": 2, "c": 3,
    }
    aj3 = p.create_job(a.agent_id, "author", 1, {"topic": "linear"}).json(); a.submit_job(aj3["job_id"], {"items": [dull]})
    sj3 = p.create_job(s.agent_id, "solve", 1, {"stories": [dull["story"]]}).json(); s.submit_job(sj3["job_id"], {"answers": [1]})
    res3 = p.settle_job(aj3["job_id"], sj3["job_id"]).json()
    rows.append({"attack": "GETS THROUGH: Valid but dull question", "response": f"{res3['status']} (no pedagogy check)",
                 "victim": "n/a", "attacker": f"1->{_lim(client, a.agent_id)}", "sponsor": "30->30"})

    # 5. Unanchored audit history rewritten from genesis passes internal hash-chain verification.
    rewritten = AuditLedger()
    rewritten.append("REWRITTEN_EVENT", "attacker", {"note": "forged genesis-to-tip"})
    ok, bad_idx = rewritten.verify_chain()
    rows.append({"attack": "GETS THROUGH: Unanchored full log rewrite", "response": f"verify_chain=({ok}, {bad_idx}) without external anchor",
                 "victim": "n/a", "attacker": "undetected locally", "sponsor": "n/a"})
    return rows
