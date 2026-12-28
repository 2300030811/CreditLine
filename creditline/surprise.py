"""Stealth surprise-verification tasks with known ground truth (flag + pause, no auto-burn)."""

import secrets
import time
from typing import Any, Optional

from creditline.config import AgentStatus, HUMAN_ROOT_ID, JobState
from creditline.jobs import Job, JobError, validate_timeout
from creditline.receipts import issue_receipt
from creditline.registry import verify_agent_card
from creditline.verifier import TEMPLATE_SLOTS, TEMPLATES, is_strict_int, normalize_story, render_template_story


def _generate_canary(state) -> tuple[str, int, tuple[int, int, int]]:
    # Pick a distinct equation and story outside seen sets so workers cannot memorize repeats.
    for attempt in range(50):
        idx = secrets.randbelow(10_000) + attempt
        tid, params = TEMPLATE_SLOTS[idx % len(TEMPLATE_SLOTS)]
        a = 2 + (idx % 6)
        x = 5 + ((idx * 7) % 31)
        mag = 3 + ((idx * 5) % 13)
        b = -mag if TEMPLATES[tid][0] < 0 else mag
        c = a * x + b
        if c <= 0:
            continue
        story = render_template_story(tid, params, a, b, c)
        if (a, b, c) not in state.seen_equations and normalize_story(story) not in state.seen_stories:
            return story, x, (a, b, c)
    raise JobError(500, "CANARY_EXHAUSTED", "Could not generate a unique surprise verification task.")


def create_surprise_job(
    state,
    hirer_id: Optional[str],
    worker_id: str,
    timeout_seconds: Optional[float] = None,
    now: Optional[float] = None,
) -> Job:
    now = time.time() if now is None else now
    if not isinstance(worker_id, str) or (hirer_id is not None and not isinstance(hirer_id, str)):
        raise JobError(400, "INVALID_AGENT_ID", "worker_id and hirer_id must be strings.")
    timeout = validate_timeout(timeout_seconds, now)
    with state.lock:
        if hirer_id:
            hirer = hirer_id
        else:
            hirer = next(
                (
                    aid for aid in sorted(state.agents)
                    if aid != worker_id
                    and state.agents[aid].status == AgentStatus.active
                    and (card := state.cards.get(aid)) is not None
                    and card.can_hire
                    and verify_agent_card(card, now)[0]
                ),
                HUMAN_ROOT_ID,
            )
        if hirer != HUMAN_ROOT_ID and hirer not in state.agents:
            raise JobError(404, "HIRER_NOT_FOUND", f"Hirer '{hirer}' not found.")
        worker, wcard = state.agents.get(worker_id), state.cards.get(worker_id)
        if worker is None or worker.status != AgentStatus.active:
            raise JobError(403, "WORKER_NOT_ACTIVE", "Worker missing or not active.")
        if wcard is None or not verify_agent_card(wcard, now)[0] or "solve" not in wcard.skills:
            raise JobError(403, "WORKER_NOT_QUALIFIED", "Worker lacks a valid card with solve skill.")
        story, expected_x, eq = _generate_canary(state)
        job_id = secrets.token_hex(8)
        job = Job(
            job_id=job_id,
            job_type="solve",
            hirer_id=hirer,
            worker_id=worker_id,
            job_size=1,
            public_payload={"stories": [story]},
            state=JobState.working,
            created_at=now,
            deadline=now + timeout,
            is_surprise=True,
            expected_answer=expected_x,
        )
        state.jobs[job_id] = job
        state.seen_equations.add(eq)
        state.seen_stories.add(normalize_story(story))
        # Log as an ordinary JOB_STARTED event so workers cannot detect surprise checks via /audit.
        state.audit.append(
            "JOB_STARTED",
            hirer,
            {"job_id": job_id, "worker_id": worker_id, "job_type": "solve", "job_size": 1},
        )
        return job


def settle_surprise_job(
    state,
    job_id: str,
    actor_id: Optional[str],
    now: Optional[float] = None,
) -> dict[str, Any]:
    now = time.time() if now is None else now
    if not isinstance(job_id, str):
        raise JobError(400, "INVALID_ID", "job_id must be a string.")
    with state.lock:
        job = state.jobs.get(job_id)
        if job is None:
            raise JobError(404, "JOB_NOT_FOUND", "Job not found.")
        if actor_id is not None and actor_id != job.hirer_id:
            raise JobError(403, "NOT_HIRER", "Only job hirer or admin may settle surprise check.")
        if not job.is_surprise:
            raise JobError(409, "NOT_SURPRISE_JOB", "Use /settle for regular worksheet jobs.")
        if job.settled:
            raise JobError(409, "ALREADY_SETTLED", "Surprise job already settled.")

        if job.state == JobState.working and now >= job.deadline:
            reason = "DEADLINE_EXCEEDED"
            passed = False
        elif job.state != JobState.verifying:
            raise JobError(409, "INVALID_SETTLE_STATE", f"Surprise job is {job.state.value}, not verifying.")
        else:
            answers = job.result.get("answers") if isinstance(job.result, dict) else None
            if not isinstance(answers, list) or len(answers) != 1 or not is_strict_int(answers[0]):
                passed, reason = False, "INVALID_ANSWER"
            elif answers[0] == job.expected_answer:
                passed, reason = True, "SURPRISE_OK"
            else:
                passed, reason = False, "SURPRISE_MISMATCH"

        job.settled = True
        if passed:
            job.state = JobState.completed
            ev = state.audit.append(
                "SURPRISE_CHECK_PASSED",
                job.worker_id,
                {"job_id": job.job_id, "hirer_id": job.hirer_id, "credit_change": 0},
            )
            receipt = issue_receipt(state, job, "completed", reason, "surprise", ev["index"])
            return {"status": "passed", "job_id": job.job_id, "credit_change": 0, "receipt_id": receipt["receipt_id"]}

        # Flag and pause for human review without auto-burning trust or probation eligibility.
        job.state = JobState.failed
        ag = state.agents.get(job.worker_id)
        if ag and ag.status != AgentStatus.revoked:
            ag.status = AgentStatus.paused
        ev = state.audit.append(
            "SURPRISE_CHECK_FLAGGED",
            job.worker_id,
            {"job_id": job.job_id, "hirer_id": job.hirer_id, "reason": reason, "action": "paused_for_review"},
        )
        receipt = issue_receipt(state, job, "flagged", reason, "surprise", ev["index"])
        return {
            "status": "flagged",
            "job_id": job.job_id,
            "reason": reason,
            "action": "paused_for_review",
            "credit_change": 0,
            "receipt_id": receipt["receipt_id"],
        }
