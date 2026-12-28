"""Autonomous Planner coordinating discovery, blind solving, tie-breaking, and failover."""

import time
from typing import Any, Callable

from agents.base import AgentClient

JOB_TIMEOUT_SECONDS = 180  # room for slow LLM calls and rate-limit retries


def _limits(planner: AgentClient) -> dict[str, int]:
    return {ag["agent_id"]: ag["credit_limit"] for ag in planner.list_agents()}


def _stopped(planner: AgentClient) -> bool:
    return any(a["agent_id"] == planner.agent_id and a["status"] != "active" for a in planner.list_agents())


def run_worksheet(
    planner: AgentClient,
    agents_by_id: dict[str, AgentClient],
    author_fn: Callable[[str, int], list[dict[str, Any]]],
    solver_fn: Callable[[str, list[str]], list[int]],
    batches: tuple[int, ...] = (2, 2, 4, 2),
    max_retries: int = 3,
    delay: float = 0.0,
) -> dict[str, Any]:
    worksheet: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []
    for batch_idx, size in enumerate(batches):
        done = False
        for attempt in range(1, max_retries + 1):
            if _stopped(planner):
                history.append({"batch": batch_idx, "event": "PLANNER_STOPPED_BY_HUMAN"})
                return {"worksheet": worksheet, "history": history}
            d_auth = planner.discover("author", size, agents_by_id)
            author_id = d_auth["selected_agent_id"]
            if author_id is None:
                history.append({"batch": batch_idx, "attempt": attempt, "event": "NO_AUTHOR", "discovery": d_auth})
                break
            author_owner = agents_by_id[author_id].owner_id
            aj = planner.create_job(author_id, "author", size, {"topic": "Class 8 linear equations"}, JOB_TIMEOUT_SECONDS).json()
            if delay:
                print(f"Batch {batch_idx + 1}: {agents_by_id[author_id].name} is working, {delay:g}s to press Stop", flush=True)
                time.sleep(delay)
            items = author_fn(author_id, size)
            if agents_by_id[author_id].submit_job(aj["job_id"], {"items": items}).status_code != 200:
                history.append({"batch": batch_idx, "event": "AUTHOR_STOPPED_OR_LATE, choosing again"})
                continue

            valid_stories = isinstance(items, list) and len(items) == size and all(
                isinstance(x, dict) and isinstance(x.get("story"), str) for x in items
            )
            stories = [x["story"] for x in items] if valid_stories else [f"placeholder {i}" for i in range(size)]

            d_s1 = planner.discover("solve", size, agents_by_id, exclude_owner_ids={author_owner})
            s1_id = d_s1["selected_agent_id"]
            if s1_id is None:
                history.append({"batch": batch_idx, "attempt": attempt, "event": "NO_SOLVER1", "discovery": d_s1})
                break
            s1_owner = agents_by_id[s1_id].owner_id
            sj1 = planner.create_job(s1_id, "solve", size, {"stories": stories}, JOB_TIMEOUT_SECONDS).json()
            seen = agents_by_id[s1_id].read_job(sj1["job_id"])["public_payload"]["stories"]  # blind: network view only
            if agents_by_id[s1_id].submit_job(sj1["job_id"], {"answers": solver_fn(s1_id, seen)}).status_code != 200:
                history.append({"batch": batch_idx, "event": "SOLVER_STOPPED_OR_LATE, choosing again"})
                continue

            settle = planner.settle_job(aj["job_id"], sj1["job_id"]).json()
            s2_id, d_s2 = None, None
            if settle.get("status") == "needs_solver2":
                d_s2 = planner.discover("solve", size, agents_by_id, exclude_owner_ids={author_owner, s1_owner})
                s2_id = d_s2["selected_agent_id"]
                if s2_id is not None:
                    sj2 = planner.create_job(s2_id, "solve", size, {"stories": stories}, JOB_TIMEOUT_SECONDS).json()
                    seen = agents_by_id[s2_id].read_job(sj2["job_id"])["public_payload"]["stories"]
                    agents_by_id[s2_id].submit_job(sj2["job_id"], {"answers": solver_fn(s2_id, seen)})
                    settle = planner.settle_job(aj["job_id"], sj1["job_id"], sj2["job_id"]).json()

            lim = _limits(planner)
            history.append({
                "batch": batch_idx, "size": size, "attempt": attempt,
                "author_id": author_id, "author_mode": d_auth["mode"], "author_discovery": d_auth["candidates_log"],
                "solver1_id": s1_id, "solver1_mode": d_s1["mode"], "solver1_discovery": d_s1["candidates_log"],
                "solver2_id": s2_id, "status": settle.get("status"), "fault": settle.get("fault"),
                "limits_after": lim,
            })
            if settle.get("status") == "completed":
                for it, res in zip(items, settle["results"]):
                    worksheet.append({"story": it["story"], "equation": f"{it['a']}x + ({it['b']}) = {it['c']}", "answer": res["solution"]})
                done = True
                break
        if not done:
            raise RuntimeError(f"Batch {batch_idx} (size {size}) could not complete after {max_retries} attempts.")
    return {"worksheet": worksheet, "history": history}
