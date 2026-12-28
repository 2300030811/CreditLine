"""One-command 3-agent CreditLine worksheet demo (in-process or --url live server)."""

import argparse
import os
import secrets

import httpx
from fastapi.testclient import TestClient

from agents.author import AuthorAgent
from agents.base import AgentClient
from agents.planner import run_worksheet
from agents.solver import solve_stories
from creditline.config import HUMAN_ROOT_ID
from creditline.gateway import create_app


def seed_demo(client, admin_key: str, card_ttl: float = 600.0, delay: float = 0.0, quiet: bool = False) -> dict:
    """Populate an existing CreditLine client/app instance using the full signed workflow."""
    hdr = {"X-Admin-Key": admin_key}
    client.post("/reset", headers=hdr).raise_for_status()

    planner = AgentClient("Planner", client)
    author = AgentClient("Author", client)
    backup = AgentClient("BackupAuthor", client)
    solver1 = AgentClient("Solver1", client)
    solver2 = AgentClient("Solver2", client)
    for ag in (planner, author, backup, solver1, solver2):
        ag.register()
    planner.publish_card(["plan"], can_hire=True, max_job_size=10, ttl=card_ttl)
    author.publish_card(["author"], can_hire=False, max_job_size=10, ttl=card_ttl)
    backup.publish_card(["author"], can_hire=False, max_job_size=10, ttl=card_ttl)
    solver1.publish_card(["solve"], can_hire=False, max_job_size=10, ttl=card_ttl)
    solver2.publish_card(["solve"], can_hire=False, max_job_size=10, ttl=card_ttl)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": planner.agent_id, "amount": 30}, headers=hdr).raise_for_status()

    gen = AuthorAgent()
    agents_by_id = {ag.agent_id: ag for ag in (planner, author, backup, solver1, solver2)}
    result = run_worksheet(planner, agents_by_id, lambda _aid, n: gen.generate(n), lambda _sid, s: solve_stories(s), delay=delay)
    audit_ok = client.get("/audit/verify").json()

    if not quiet:
        print("=== CreditLine 3-Agent Worksheet Demo ===")
        print(f"Planner={planner.agent_id[:8]} | Author={author.agent_id[:8]} | Backup={backup.agent_id[:8]} | Solver1={solver1.agent_id[:8]} | Solver2={solver2.agent_id[:8]}")
        for h in result["history"]:
            if "event" in h:
                print(f"Batch {h['batch'] + 1}: {h['event']}")
                continue
            lim = h["limits_after"]
            aid, sid = h["author_id"], h["solver1_id"]
            print(f"Batch {h['batch'] + 1} (size {h['size']}): status={h['status']} | "
                  f"{agents_by_id[aid].name}[{h['author_mode']}]->{lim[aid]} | {agents_by_id[sid].name}[{h['solver1_mode']}]->{lim[sid]}")
        print(f"\n--- Class 8 Worksheet: {len(result['worksheet'])} questions ---")
        for i, q in enumerate(result["worksheet"], 1):
            print(f"{i:2d}. {q['story']}  [Ans: x={q['answer']}]")
        print(f"\nAudit Chain Valid: {audit_ok['valid']} (first_bad_index={audit_ok['first_bad_index']})")
    finished = [h for h in result["history"] if "status" in h]
    chosen_author = finished[-1]["author_id"] if finished else None
    chosen_solver = finished[-1]["solver1_id"] if finished else None
    return {"result": result, "audit": audit_ok, "author_id": chosen_author, "solver1_id": chosen_solver}


def run_demo(base_url: str | None = None, admin_key: str | None = None, delay: float = 0.0) -> dict:
    token = admin_key or os.environ.get("CREDITLINE_ADMIN_TOKEN") or secrets.token_urlsafe(18)
    client = httpx.Client(base_url=base_url, timeout=15) if base_url else TestClient(create_app(admin_token=token))
    return seed_demo(client, token, delay=delay)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=None, help="Live gateway URL, e.g. http://127.0.0.1:8000")
    p.add_argument("--admin-key", default=None, help="Admin token for live server")
    p.add_argument("--delay", type=float, default=0.0, help="Seconds each author job stays open, so a human can Stop it")
    args = p.parse_args()
    run_demo(args.url, args.admin_key, args.delay)
