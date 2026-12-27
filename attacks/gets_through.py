"""Honest residual limits: attacks that DO get through CreditLine."""

from agents.base import AgentClient
from creditline.audit import AuditLedger
from creditline.config import HUMAN_ROOT_ID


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

    # 2. Colluding Author + Solver with two attacker-created owner keys pass semantic mismatch.
    client.post("/reset", headers=hdr).raise_for_status()
    p = AgentClient("Planner", client); p.register(); p.publish_card(["plan"], can_hire=True, max_job_size=10)
    a = AgentClient("ColludeA", client); a.register(); a.publish_card(["author"], max_job_size=10)
    s = AgentClient("ColludeS", client); s.register(); s.publish_card(["solve"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p.agent_id, "amount": 30}, headers=hdr)
    bad_semantic = {"story": "2 apples LESS 3 equals 11. Find x.", "a": 2, "b": 3, "c": 11}
    aj = p.create_job(a.agent_id, "author", 1, {"topic": "linear"}).json(); a.submit_job(aj["job_id"], {"items": [bad_semantic]})
    sj = p.create_job(s.agent_id, "solve", 1, {"stories": [bad_semantic["story"]]}).json(); s.submit_job(sj["job_id"], {"answers": [4]})
    res2 = p.settle_job(aj["job_id"], sj["job_id"]).json()
    rows.append({"attack": "GETS THROUGH: Colluding distinct-key owners", "response": f"{res2['status']} (semantic flip passed math check)",
                 "victim": "n/a", "attacker": f"0->{_lim(client, a.agent_id)}", "sponsor": "30->30"})

    # 3. Valid but pedagogically dull question passes deterministic math rules.
    dull = {"story": "1 box plus 2 equals 3. Find x.", "a": 1, "b": 2, "c": 3}
    aj3 = p.create_job(a.agent_id, "author", 1, {"topic": "linear"}).json(); a.submit_job(aj3["job_id"], {"items": [dull]})
    sj3 = p.create_job(s.agent_id, "solve", 1, {"stories": [dull["story"]]}).json(); s.submit_job(sj3["job_id"], {"answers": [1]})
    res3 = p.settle_job(aj3["job_id"], sj3["job_id"]).json()
    rows.append({"attack": "GETS THROUGH: Valid but dull question", "response": f"{res3['status']} (no pedagogy check)",
                 "victim": "n/a", "attacker": f"1->{_lim(client, a.agent_id)}", "sponsor": "30->30"})

    # 4. Unanchored audit history rewritten from genesis passes internal hash-chain verification.
    rewritten = AuditLedger()
    rewritten.append("REWRITTEN_EVENT", "attacker", {"note": "forged genesis-to-tip"})
    ok, bad_idx = rewritten.verify_chain()
    rows.append({"attack": "GETS THROUGH: Unanchored full log rewrite", "response": f"verify_chain=({ok}, {bad_idx}) without external anchor",
                 "victim": "n/a", "attacker": "undetected locally", "sponsor": "n/a"})
    return rows
