"""Extra accounts try to praise a bad agent, manufacture receipts, and sabotage honest agents."""

from agents.author import make_item
from agents.base import AgentClient
from agents.solver import solve_story
from creditline.config import HUMAN_ROOT_ID
from creditline.trust import TrustEngine


def _agent(client, name: str, skills: list[str], can_hire: bool = False) -> AgentClient:
    ag = AgentClient(name, client)
    ag.register()
    ag.publish_card(skills, can_hire=can_hire, max_job_size=10)
    return ag


def _profile(client, aid: str) -> dict:
    return next(a for a in client.get("/agents").json() if a["agent_id"] == aid)


def _probation(client) -> int:
    return client.get("/trust/snapshot").json()["probation_budget"]


def _honest_job(planner, author, solver, idx: int) -> str:
    it = make_item(idx)
    aj = planner.create_job(author.agent_id, "author", 1, {"topic": "linear"}).json()
    author.submit_job(aj["job_id"], {"items": [it]})
    sj = planner.create_job(solver.agent_id, "solve", 1, {"stories": [it["story"]]}).json()
    solver.submit_job(sj["job_id"], {"answers": [solve_story(it["story"])]})
    assert planner.settle_job(aj["job_id"], sj["job_id"]).json()["status"] == "completed"
    return aj["job_id"]


def _row(attack: str, response: str, attacker: str = "n/a", victim: str = "n/a", sponsor: str = "n/a") -> dict:
    return {"attack": attack, "response": response, "attacker": attacker, "victim": victim, "sponsor": sponsor}


def run(client, hdr: dict) -> list[dict]:
    client.post("/reset", headers=hdr).raise_for_status()
    planner = _agent(client, "Planner", ["plan"], can_hire=True)
    author = _agent(client, "Author", ["author"])
    solver = _agent(client, "Solver", ["solve"])
    shill = _agent(client, "Shill", ["author"])
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": planner.agent_id, "amount": 30}, headers=hdr)
    real_receipt = _honest_job(planner, shill, solver, 0)  # one genuine job, so a real receipt exists
    before = _profile(client, shill.agent_id)["credit_limit"]
    fakes = [_agent(client, f"Sybil{i}", ["plan"], can_hire=True) for i in range(10)]
    sent: list[int] = []

    def praise(fake, job_id: str) -> int:
        sent.append(5)
        return fake.submit_review(job_id, 5, "amazing").status_code

    def credit_change() -> str:
        return f"{before}->{_profile(client, shill.agent_id)['credit_limit']}"

    rows = []
    codes = [praise(f, f"made-up-{i}") for i, f in enumerate(fakes)]
    rows.append(_row("10 fake accounts review a made-up job", f"{codes.count(200)}/10 accepted ({codes[0]})", credit_change()))
    codes = [praise(f, real_receipt) for f in fakes]
    rows.append(_row("10 fake accounts reuse a real receipt", f"{codes.count(200)}/10 accepted ({codes[0]})", credit_change()))
    codes = [f.create_job(shill.agent_id, "author", 1, {}).status_code for f in fakes]
    rows.append(_row("10 fake accounts hire to make receipts", f"{codes.count(200)}/10 jobs created ({codes[0]})", credit_change()))
    naive = sum(sent) / len(sent)
    rows.append(_row("What a naive star average would show", f"{naive:.1f}/5.0 from {len(sent)} fake reviews", credit_change()))

    codes = [fakes[0].create_job(v.agent_id, k, 1, {"stories": ["x"]}, 0.01).status_code for v, k in ((author, "author"), (solver, "solve"))]
    status = _profile(client, author.agent_id)["status"]
    rows.append(_row("Fake account hires honest agents to fail", f"{codes.count(200)}/2 jobs created ({codes[0]})", victim=status))

    pool = _probation(client)
    codes = [f.create_job(shill.agent_id, "author", 2, {}, 10**6).status_code for f in fakes[:5]]
    rows.append(_row("Fake accounts drain the newcomer pool", f"{codes.count(200)}/5 jobs created ({codes[0]})", victim=f"pool {pool}->{_probation(client)}"))

    assert planner.submit_review(real_receipt, 5, "real").status_code == 200
    r = planner.submit_review(real_receipt, 5, "again")
    rows.append(_row("Receipt reuse by the real hirer", f"{r.status_code} {r.json()['error_code']}", credit_change()))
    r = planner.create_job(planner.agent_id, "author", 1, {"topic": "self"})
    rows.append(_row("Self-hire job creation", f"{r.status_code} {r.json()['error_code']}", "blocked"))

    # The two rows below exercise the trust maths directly (agents cannot vouch for each other over HTTP).
    t = TrustEngine()
    ring = [f"ring_{i}" for i in range(1000)]
    for i, f in enumerate(ring):
        t.vouch(f, ring[(i + 1) % len(ring)], 30)
    rows.append(_row("[engine sim] 1000-account vouch ring", f"blast_radius={t.blast_radius(ring)}"))
    t = TrustEngine()
    t.vouch(HUMAN_ROOT_ID, "P", 30)
    t.vouch("P", ring[0], 4)
    for f in ring[1:100]:
        t.vouch(ring[0], f, 30)
    rows.append(_row("[engine sim] 1 trusted (4) + 99 fakes", f"blast_radius={t.blast_radius(ring[:100])}"))
    return rows
