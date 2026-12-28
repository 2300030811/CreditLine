"""Job-bound worksheet settlement linking verifying author and blind solver jobs."""

import time
from typing import Any, Optional

from creditline.config import JobState
from creditline.jobs import Job, JobError, fail_and_freeze, human_stop_job
from creditline.receipts import funding_source_for, issue_receipt
from creditline.verifier import is_strict_int, normalize_story, verify_item


def _extract_batch(job: Job, key: str) -> Optional[list]:
    if not isinstance(job.result, dict):
        return None
    val = job.result.get(key)
    return val if isinstance(val, list) and len(val) == job.job_size else None


def _complete(state, job: Job) -> None:
    if not job.settled:
        funding = funding_source_for(state, job.job_id, job.is_surprise)
        job.state, job.settled = JobState.completed, True
        state.trust.settle_success(job.job_id)
        ev = state.audit.append(
            "JOB_COMPLETED",
            job.worker_id,
            {"job_id": job.job_id, "job_size": job.job_size, "funding_source": funding},
        )
        issue_receipt(state, job, "completed", "OK", funding, ev["index"])


def _stop_others(state, reason: str, *jobs: Optional[Job]) -> None:
    for j in jobs:
        if j is not None:
            human_stop_job(state, j, reason)


def _solver2_valid(items: list, a2: list) -> bool:
    return all(is_strict_int(a2[i]) and items[i]["a"] * a2[i] + items[i]["b"] == items[i]["c"] for i in range(len(items)))


def settle_worksheet(state, job_id: str, actor_id: Optional[str], solver1_job_id: Optional[str] = None,
                     solver2_job_id: Optional[str] = None, now: Optional[float] = None) -> dict[str, Any]:
    now = time.time() if now is None else now
    if solver1_job_id is not None and not isinstance(solver1_job_id, str):
        raise JobError(400, "INVALID_SOLVER_ID", "solver1_job_id must be a string.")
    if solver2_job_id is not None and not isinstance(solver2_job_id, str):
        raise JobError(400, "INVALID_SOLVER_ID", "solver2_job_id must be a string.")
    with state.lock:
        aj = state.jobs.get(job_id)
        if aj is None:
            raise JobError(404, "JOB_NOT_FOUND", "Job not found.")
        if actor_id is not None and actor_id != aj.hirer_id:
            raise JobError(403, "NOT_HIRER", "Only job hirer or admin may settle.")
        if aj.is_surprise:
            raise JobError(409, "INVALID_SETTLE_STATE", "Use /settle_surprise for surprise verification jobs.")
        if aj.state == JobState.working and now >= aj.deadline:
            fail_and_freeze(state, aj, "DEADLINE_EXCEEDED")
            return {"status": "failed", "fault": aj.job_type, "reason": "DEADLINE_EXCEEDED"}
        if aj.settled or aj.state != JobState.verifying or aj.job_type != "author" or not solver1_job_id:
            raise JobError(409, "INVALID_SETTLE_STATE", "Author job must be verifying with solver1_job_id.")
        s1 = state.jobs.get(solver1_job_id)
        s2 = state.jobs.get(solver2_job_id) if solver2_job_id else None
        if s2 is not None and s1 is not None and s2.job_id == s1.job_id:
            raise JobError(409, "INVALID_SOLVER_JOB", "solver2_job must differ from solver1_job.")
        to_check = [("solver1", s1)]
        if solver2_job_id:
            to_check.append(("solver2", s2))
        for label, sj in to_check:
            timed_out = sj is not None and sj.state == JobState.working and now >= sj.deadline
            if (
                sj is None
                or sj.is_surprise
                or sj.settled
                or sj.job_type != "solve"
                or sj.hirer_id != aj.hirer_id
                or (sj.state != JobState.verifying and not timed_out)
            ):
                raise JobError(409, "INVALID_SOLVER_JOB", f"{label}_job invalid or not verifying.")
        for label, sj in to_check:
            if sj.state == JobState.working and now >= sj.deadline:
                fail_and_freeze(state, sj, "DEADLINE_EXCEEDED")
                _stop_others(state, f"{label.upper()}_TIMEOUT", aj, s2 if label == "solver1" else s1)
                return {"status": "failed", "fault": label, "reason": "DEADLINE_EXCEEDED"}
        ac, c1 = state.cards.get(aj.worker_id), state.cards.get(s1.worker_id)
        c2 = state.cards.get(s2.worker_id) if s2 else None
        if ac is None or c1 is None or (s2 and c2 is None):
            raise JobError(403, "MISSING_CARD", "Job worker card is missing.")
        owners = {ac.owner_id, c1.owner_id}
        if len(owners) < 2 or (s2 and c2.owner_id in owners):
            raise JobError(403, "SAME_OWNER_CONFLICT", "Author and solvers must have distinct owners.")

        items, a1 = _extract_batch(aj, "items"), _extract_batch(s1, "answers")
        a2 = _extract_batch(s2, "answers") if s2 else None
        if items is None:
            fail_and_freeze(state, aj, "BAD_BATCH_LENGTH")
            _stop_others(state, "AUTHOR_FAILED", s1, s2)
            return {"status": "failed", "fault": "author", "reason": "BAD_BATCH_LENGTH"}
        if all(isinstance(it, dict) and isinstance(it.get("story"), str) for it in items):
            expected_stories = [it["story"] for it in items]
            if s1.public_payload.get("stories") != expected_stories or (s2 and s2.public_payload.get("stories") != expected_stories):
                raise JobError(400, "STORY_MISMATCH", "Solver stories must exactly match Author item stories.")
        if a1 is None or s1.job_size != aj.job_size:
            fail_and_freeze(state, s1, "BAD_BATCH_LENGTH")
            _stop_others(state, "SOLVER1_FAILED", aj, s2)
            return {"status": "failed", "fault": "solver1", "reason": "BAD_BATCH_LENGTH"}
        if s2 and (a2 is None or s2.job_size != aj.job_size):
            fail_and_freeze(state, s2, "BAD_BATCH_LENGTH")
            _stop_others(state, "SOLVER2_FAILED", aj, s1)
            return {"status": "failed", "fault": "solver2", "reason": "BAD_BATCH_LENGTH"}

        b_eqs, b_stories, results = set(state.seen_equations), set(state.seen_stories), []
        for i, it in enumerate(items):
            v = verify_item(it, a1[i], b_eqs, b_stories, a2[i] if a2 is not None else None)
            results.append(v)
            if v["status"] == "passed" or v["fault"] == "solver1":
                if isinstance(it, dict) and all(is_strict_int(it.get(k)) for k in ("a", "b", "c")) and isinstance(it.get("story"), str):
                    b_eqs.add((it["a"], it["b"], it["c"]))
                    b_stories.add(normalize_story(it["story"]))

        if any(r["fault"] in ("author", "error") for r in results):
            reasons = ",".join(sorted({r["reason"] for r in results if r["fault"] in ("author", "error")}))
            fail_and_freeze(state, aj, f"VERIFIER_FAILED_AUTHOR:{reasons}")
            _stop_others(state, "AUTHOR_FAILED", s1, s2)
            return {"status": "failed", "fault": "author", "results": results}
        if any(r["fault"] == "solver1" for r in results):
            reasons = ",".join(sorted({r["reason"] for r in results if r["fault"] == "solver1"}))
            fail_and_freeze(state, s1, f"VERIFIER_FAILED_SOLVER1:{reasons}")
            if any(r["status"] == "human_review" for r in results):
                _stop_others(state, "THREE_WAY_SPLIT", aj, s2)
                return {"status": "human_review", "fault": None, "results": results}
            _complete(state, aj)
            if s2:
                _complete(state, s2) if _solver2_valid(items, a2) else fail_and_freeze(state, s2, "VERIFIER_FAILED_SOLVER2")
            state.seen_equations, state.seen_stories = b_eqs, b_stories
            return {"status": "failed", "fault": "solver1", "results": results}
        if any(r["status"] == "human_review" for r in results):
            if s2 is None:
                return {"status": "needs_solver2", "results": results}
            _stop_others(state, "THREE_WAY_SPLIT", aj, s1, s2)
            return {"status": "human_review", "fault": None, "results": results}
        _complete(state, aj)
        _complete(state, s1)
        if s2:
            if _solver2_valid(items, a2):
                _complete(state, s2)
            else:
                fail_and_freeze(state, s2, "VERIFIER_FAILED_SOLVER2")
                state.seen_equations, state.seen_stories = b_eqs, b_stories
                return {"status": "failed", "fault": "solver2", "results": results}
        state.seen_equations, state.seen_stories = b_eqs, b_stories
        return {"status": "completed", "results": results}
