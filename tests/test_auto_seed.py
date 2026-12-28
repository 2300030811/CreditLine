"""Tests for env-gated same-instance demo auto-seeding on startup."""

import inspect
import time

from fastapi.testclient import TestClient

from agents.base import AgentClient
from creditline.config import AUTO_SEED_ENV, DEMO_SEED_CARD_TTL_SECONDS, HUMAN_ROOT_ID
from creditline.gateway import create_app
from creditline.registry import verify_agent_card

ADMIN = "auto-seed-test-token"


def test_default_startup_stays_empty(monkeypatch):
    monkeypatch.delenv(AUTO_SEED_ENV, raising=False)
    with TestClient(create_app(admin_token=ADMIN)) as c:
        assert c.get("/agents").json() == []
        assert c.get("/audit").json() == []
        assert c.get("/jobs").json() == []
        assert c.get("/receipts").json() == []
    assert inspect.signature(AgentClient.publish_card).parameters["ttl"].default == 600


def test_auto_seed_populates_same_app_instance_with_7d_cards(monkeypatch):
    monkeypatch.setenv(AUTO_SEED_ENV, "1")
    app = create_app(admin_token=ADMIN)
    state_before = app.state.creditline

    with TestClient(app) as c:
        # Same AppState object, no recursive app created.
        assert c.app.state.creditline is state_before
        agents = c.get("/agents").json()
        assert len(agents) == 5
        now = time.time()
        for ag in agents:
            card = state_before.cards[ag["agent_id"]]
            assert verify_agent_card(card, now)[0] is True
            assert ag["card_valid"] is True
            assert card.expires_at - now > DEMO_SEED_CARD_TTL_SECONDS - 60

        snap = c.get("/trust/snapshot").json()
        planner = next(a for a in agents if a["can_hire"])
        assert snap["links"][HUMAN_ROOT_ID][planner["agent_id"]] == 30
        assert sum(1 for a in agents if a["human_backed_credit"] == 10) == 2

        jobs = c.get("/jobs").json()
        completed = [j for j in jobs if j["state"] == "completed"]
        receipts = c.get("/receipts").json()
        audit = c.get("/audit").json()
        assert len(completed) == 8 and len(receipts) == 8 and len(audit) >= 20
        assert c.get("/audit/verify").json() == {"valid": True, "first_bad_index": None}

        exp = c.get("/state/export").json()
        assert len(exp["agents"]) == 5 and exp["audit_verify"]["valid"] is True
        assert ADMIN not in str(exp)
        assert ADMIN not in c.get("/").text
