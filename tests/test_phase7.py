from fastapi.testclient import TestClient

from agents.base import AgentClient
from creditline.config import HUMAN_ROOT_ID
from creditline.gateway import create_app

ADMIN = "phase7-test-token"
HDR = {"X-Admin-Key": ADMIN}


def test_dashboard_midtask_stop_revoke_and_blast_radius():
    c = TestClient(create_app(admin_token=ADMIN))
    html = c.get("/")
    assert html.status_code == 200 and "CreditLine Mission Control" in html.text
    assert 'id="trustSvg"' in html.text and 'id="kpiTotal"' in html.text and 'id="kpiAudit"' in html.text
    assert "Trust Simulator" in html.text and "Human credit" in html.text and "Earned rep" in html.text and "Probation" in html.text
    assert 'id="simAfter"' in html.text and 'id="simSponsor"' in html.text and 'id="btnExport"' in html.text
    assert "innerHTML" not in html.text
    assert ADMIN not in html.text and "dev-human-admin" not in html.text

    # Operator auth check endpoint verifies X-Admin-Key before UI unlocks admin buttons.
    assert c.get("/admin/auth/check").status_code == 403
    assert c.get("/admin/auth/check", headers={"X-Admin-Key": "wrong"}).status_code == 403
    assert c.get("/admin/auth/check", headers=HDR).json() == {"authenticated": True}

    p = AgentClient("Planner", c); p.register(); p.publish_card(["plan"], can_hire=True, max_job_size=10)
    a = AgentClient("Author", c); a.register(); a.publish_card(["author"], max_job_size=10)
    c.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": p.agent_id, "amount": 30}, headers=HDR)
    c.post("/admin/vouch", json={"from_id": p.agent_id, "to_id": a.agent_id, "amount": 6}, headers=HDR)

    # Blast radius & Trust Simulator match exact engine calculation (both by id and owner_id).
    assert c.post("/trust/blast_radius", json={"agent_ids": [a.agent_id]}).json()["blast_radius"] == 6
    assert c.post("/trust/blast_radius", json={"owner_id": a.owner_id}).json()["blast_radius"] == 6
    sim = c.post("/trust/simulate", json={"agent_ids": [a.agent_id]}).json()
    assert sim["current_exposure"] == 6 and sim["after_revocation_exposure"] == 0 and sim["upstream_sponsor_exposure"] == 6
    exp = c.get("/state/export").json()
    assert exp["audit_verify"]["valid"] is True and ADMIN not in str(exp)

    # Mid-task human stop refunds capacity with zero penalty and blocks late submit.
    jb = p.create_job(a.agent_id, "author", 4, {"topic": "linear"}).json()["job_id"]
    assert c.post(f"/admin/stop/{a.agent_id}", headers=HDR).json()["stopped_jobs"] == 1
    assert c.app.state.creditline.trust.hire_capacity(p.agent_id, a.agent_id) == 6
    assert a.submit_job(jb, {"items": []}).status_code == 403

    # Revoke wipes credit and cannot be undone via Resume.
    assert c.post(f"/admin/agents/{a.agent_id}/status", json={"status": "revoked"}, headers=HDR).status_code == 200
    assert c.post(f"/admin/agents/{a.agent_id}/status", json={"status": "active"}, headers=HDR).json()["error_code"] == "REVOKED_IS_PERMANENT"
    assert c.app.state.creditline.trust.effective_limit(a.agent_id) == 0

    # Stop all + Reset clears everything cleanly.
    assert c.post("/admin/stop_all", headers=HDR).status_code == 200
    assert c.post("/reset", headers=HDR).status_code == 200
    assert c.get("/agents").json() == [] and c.get("/audit").json() == []
