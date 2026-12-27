"""Fake review & Sybil ring attacks vs. naive 5-star average."""

from agents.author import make_item
from agents.base import AgentClient
from agents.solver import solve_story
from creditline.config import HUMAN_ROOT_ID
from creditline.trust import TrustEngine


def run(client, hdr: dict) -> list[dict]:
    client.post("/reset", headers=hdr).raise_for_status()
    planner = AgentClient("Planner", client)
    author = AgentClient("Author", client)
    solver = AgentClient("Solver", client)
    for ag in (planner, author, solver):
        ag.register()
    planner.publish_card(["plan"], can_hire=True, max_job_size=10)
    author.publish_card(["author"], max_job_size=10)
    solver.publish_card(["solve"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": planner.agent_id, "amount": 30}, headers=hdr)
    rows = []

    # 1. Review without completed job receipt.
    r1 = planner.submit_review("no-such-job", 5, "fake praise")
    rows.append({"attack": "Unverified review (no receipt)", "response": f"{r1.status_code} {r1.json()['error_code']}",
                 "victim": "n/a", "attacker": "0->0", "sponsor": "n/a"})

    # 2. Complete a real job, review once, then reuse receipt.
    it = make_item(0)
    aj = planner.create_job(author.agent_id, "author", 1, {"topic": "linear"}).json()
    author.submit_job(aj["job_id"], {"items": [it]})
    sj = planner.create_job(solver.agent_id, "solve", 1, {"stories": [it["story"]]}).json()
    solver.submit_job(sj["job_id"], {"answers": [solve_story(it["story"])]})
    assert planner.settle_job(aj["job_id"], sj["job_id"]).json()["status"] == "completed"
    assert planner.submit_review(sj["job_id"], 5, "real").status_code == 200
    r2 = planner.submit_review(sj["job_id"], 5, "reuse")
    lim_s = next(a["credit_limit"] for a in client.get("/agents").json() if a["agent_id"] == solver.agent_id)
    rows.append({"attack": "Receipt reuse (2nd review)", "response": f"{r2.status_code} {r2.json()['error_code']}",
                 "victim": "n/a", "attacker": f"{lim_s}->{lim_s}", "sponsor": "n/a"})

    # 3. Self-hire attempt via discovery and direct /jobs/create.
    r3 = planner.create_job(planner.agent_id, "author", 1, {"topic": "self"})
    rows.append({"attack": "Self-hire job creation", "response": f"{r3.status_code} {r3.json()['error_code']}",
                 "victim": "n/a", "attacker": "blocked", "sponsor": "n/a"})

    # 4. Closed Sybil rings of 10, 100, and 1000 fakes (10 also registered live on gateway).
    live_fakes = [AgentClient(f"Sybil{i}", client) for i in range(10)]
    for ag in live_fakes:
        ag.register(); ag.publish_card(["author"], max_job_size=10)
    live_max = max(a["credit_limit"] for a in client.get("/agents").json() if a["name"].startswith("Sybil"))
    for count in (10, 100, 1000):
        t = TrustEngine()
        fakes = [f"fake_{i}" for i in range(count)]
        for i, f in enumerate(fakes):
            t.vouch(f, fakes[(i + 1) % count], 30)
        br = t.blast_radius(fakes)
        shown = live_max if count == 10 else t.effective_limit(fakes[0])
        rows.append({"attack": f"Sybil ring ({count} fakes, naive 5.0/5.0)", "response": f"CreditLine={shown}, blast_radius={br}",
                     "victim": "n/a", "attacker": f"0->{shown} (vs 5.0*)", "sponsor": "0->0"})

    # 5. One compromised fake earning 4 inside a 100-fake ring.
    t = TrustEngine()
    t.vouch(HUMAN_ROOT_ID, "P", 30)
    ring = [f"rf_{i}" for i in range(100)]
    t.vouch("P", ring[0], 4)
    for f in ring[1:]:
        t.vouch(ring[0], f, 30)
    rows.append({"attack": "1 compromised fake (4) + 99 fakes", "response": f"blast_radius={t.blast_radius(ring)} (not 400)",
                 "victim": "n/a", "attacker": "4->4 capped", "sponsor": "30->30"})
    return rows
