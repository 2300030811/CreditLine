"""Regressions: each of these succeeded against commit f6d306c."""

import time

from fastapi.testclient import TestClient

from agents.base import AgentClient
from creditline.config import HUMAN_ROOT_ID
from creditline.gateway import create_app

HDR = {"X-Admin-Key": "t"}


def _network():
    c = TestClient(create_app(admin_token="t"))

    def agent(name, skills, can_hire=False):
        ag = AgentClient(name, c)
        ag.register()
        ag.publish_card(skills, can_hire=can_hire)
        return ag

    def vouch(src, dst, amount):
        c.post("/admin/vouch", json={"from_id": src, "to_id": dst.agent_id, "amount": amount}, headers=HDR).raise_for_status()

    planner, author = agent("Planner", ["plan"], True), agent("Author", ["author"])
    vouch(HUMAN_ROOT_ID, planner, 30)
    vouch(planner.agent_id, author, 8)
    return c, agent, vouch, planner, author


def _credit(c, ag):
    return c.post("/trust/blast_radius", json={"agent_ids": [ag.agent_id]}).json()["blast_radius"]


def _status(c, ag):
    return next(a["status"] for a in c.get("/agents").json() if a["agent_id"] == ag.agent_id)


def test_self_declared_can_hire_is_not_enough():
    c, agent, vouch, _planner, author = _network()
    stranger = agent("Mallory", ["plan"], True)
    r = stranger.create_job(author.agent_id, "author", 1, {}, 0.01)
    assert r.status_code == 403, r.json()
    assert r.json()["error_code"] == "HIRER_NOT_VOUCHED"
    assert _status(c, author) == "active"
    assert c.get("/trust/snapshot").json()["probation_budget"] == 10
    vouch(author.agent_id, stranger, 5)  # credit from another agent does not grant hiring either
    assert stranger.create_job(author.agent_id, "author", 1, {}).status_code == 403


def test_human_pause_does_not_punish():
    c, _agent, _vouch, planner, author = _network()
    job = planner.create_job(author.agent_id, "author", 2, {}, 0.05).json()["job_id"]
    c.post(f"/admin/agents/{author.agent_id}/status", json={"status": "paused"}, headers=HDR)
    time.sleep(0.07)
    assert planner.settle_job(job).status_code == 409
    assert _credit(c, author) == 8


def test_stopping_a_hirer_cancels_the_jobs_it_created():
    c, _agent, _vouch, planner, author = _network()
    planner.create_job(author.agent_id, "author", 2, {})
    r = c.post(f"/admin/stop/{planner.agent_id}", headers=HDR).json()
    assert r["stopped_jobs"] == 1
    assert [j["state"] for j in c.get("/jobs").json()] == ["rejected"]
    assert _credit(c, author) == 8 and _status(c, author) == "active"
