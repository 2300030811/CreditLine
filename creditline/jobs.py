"""Job state machine, atomic creation/submission, cancellation, and review gating."""

import math
import secrets
import time
from dataclasses import dataclass
from typing import Any, Optional

from creditline.config import AgentStatus, DEFAULT_JOB_TIMEOUT_SECONDS, HUMAN_ROOT_ID, JobState
from creditline.receipts import funding_source_for, issue_receipt
from creditline.registry import verify_agent_card
from creditline.verifier import is_strict_int


def validate_timeout(timeout_seconds: Any, now: float) -> float:
    timeout = DEFAULT_JOB_TIMEOUT_SECONDS if timeout_seconds is None else timeout_seconds
    try:
        ok = (not isinstance(timeout, bool) and isinstance(timeout, (int, float))
              and math.isfinite(timeout) and timeout > 0 and math.isfinite(now + timeout))
    except OverflowError:
        ok = False
    if not ok:
        raise JobError(400, "INVALID_TIMEOUT", "timeout_seconds must be a finite positive number.")
    return timeout


class JobError(ValueError):
    def __init__(self, status_code: int, error_code: str, detail: str):
        super().__init__(detail)
        self.status_code, self.error_code, self.detail = status_code, error_code, detail


@dataclass
class Job:
    job_id: str
    job_type: str
    hirer_id: str
    worker_id: str
    job_size: int
    public_payload: dict[str, Any]
    state: JobState
    created_at: float
    deadline: float
    result: Optional[dict[str, Any]] = None
    review_used: bool = False
    settled: bool = False
    is_surprise: bool = False
    expected_answer: Optional[int] = None


def sanitize_job(job: Job) -> dict[str, Any]:
    # Never expose result, is_surprise, or expected_answer in public job views.
    return {"job_id": job.job_id, "job_type": job.job_type, "hirer_id": job.hirer_id, "worker_id": job.worker_id,
            "job_size": job.job_size, "state": job.state.value, "created_at": job.created_at,
            "deadline": job.deadline, "review_used": job.review_used, "settled": job.settled,
            "public_payload": dict(job.public_payload)}


def fail_and_freeze(state, job: Job, reason: str) -> None:
    newly_settled = not job.settled
    funding = funding_source_for(state, job.job_id, job.is_surprise)
    if newly_settled:
        job.state, job.settled = JobState.failed, True
        state.trust.settle_failure(job.job_id)
    ag = state.agents.get(job.worker_id)
    if ag and ag.status != AgentStatus.revoked:
        ag.status = AgentStatus.paused
    ev = state.audit.append("JOB_FAILED", job.worker_id, {"job_id": job.job_id, "hirer_id": job.hirer_id, "reason": reason})
    if newly_settled:
        issue_receipt(state, job, "failed", reason, funding, ev["index"])
    for other in list(state.jobs.values()):
        if other.job_id != job.job_id and other.worker_id == job.worker_id and other.state in (JobState.working, JobState.verifying):
            other.state, other.settled = JobState.rejected, True
            if not other.is_surprise:
                state.trust.settle_human_stop(other.job_id, restore_worker_link=False)
            state.audit.append("SIBLING_JOB_CANCELLED", job.worker_id, {"job_id": other.job_id, "trigger": job.job_id})


def human_stop_job(state, job: Job, reason: str, restore_worker_link: bool = True) -> None:
    if job.settled or job.state not in (JobState.submitted, JobState.working, JobState.verifying):
        return
    job.state, job.settled = JobState.rejected, True
    if not job.is_surprise:
        state.trust.settle_human_stop(job.job_id, restore_worker_link=restore_worker_link)
    state.audit.append("JOB_STOPPED", job.worker_id, {"job_id": job.job_id, "reason": reason})


def cancel_agent_jobs(state, agent_id: str, reason: str = "HUMAN_STOP", restore_worker_link: bool = True) -> int:
    count = 0
    ag = state.agents.get(agent_id)
    revoked = (ag is not None and ag.status == AgentStatus.revoked) or state.trust.is_revoked(agent_id)
    if ag and ag.status != AgentStatus.revoked:
        ag.status = AgentStatus.paused
    for job in list(state.jobs.values()):
        if job.settled or job.state not in (JobState.submitted, JobState.working, JobState.verifying):
            continue
        res = state.trust.get_reservation(job.job_id) if revoked else None
        in_path = res is not None and any(agent_id in (u, v) for u, v, _ in res.edge_deductions)
        if job.worker_id == agent_id or job.hirer_id == agent_id or (revoked and in_path):
            restore = restore_worker_link or job.worker_id != agent_id
            human_stop_job(state, job, reason, restore_worker_link=restore)
            count += 1
    return count


def create_job(state, hirer_id: str, worker_id: str, job_type: str, job_size: int,
               public_payload: dict[str, Any], timeout_seconds: Optional[float] = None, now: Optional[float] = None) -> Job:
    now = time.time() if now is None else now
    if not isinstance(hirer_id, str) or not isinstance(worker_id, str):
        raise JobError(400, "INVALID_AGENT_ID", "hirer_id and worker_id must be strings.")
    if job_type not in ("author", "solve") or not is_strict_int(job_size) or job_size <= 0:
        raise JobError(400, "INVALID_JOB_SPEC", "job_type ('author'|'solve') and positive int job_size required.")
    if not isinstance(public_payload, dict):
        raise JobError(400, "INVALID_PAYLOAD", "public_payload must be a dict.")
    if job_type == "solve":
        raw_stories = public_payload.get("stories")
        if not isinstance(raw_stories, list) or len(raw_stories) != job_size or not all(isinstance(s, str) for s in raw_stories):
            raise JobError(400, "INVALID_PAYLOAD", "solve payload requires stories list matching job_size.")
        payload = {"stories": list(raw_stories)}
    else:
        payload = {"topic": str(public_payload.get("topic", "linear"))}
    timeout = validate_timeout(timeout_seconds, now)
    with state.lock:
        if hirer_id == worker_id:
            raise JobError(403, "SELF_HIRE_FORBIDDEN", "An agent cannot hire itself.")
        # can_hire is self-signed, so the human vouch is what actually grants the right to hire.
        if hirer_id != HUMAN_ROOT_ID and not state.trust.is_human_vouched(hirer_id):
            raise JobError(403, "HIRER_NOT_VOUCHED", "Only an agent vouched by the human may hire.")
        worker, wcard = state.agents.get(worker_id), state.cards.get(worker_id)
        if worker is None or worker.status != AgentStatus.active:
            raise JobError(403, "WORKER_NOT_ACTIVE", "Worker missing or not active.")
        if wcard is None or not verify_agent_card(wcard, now)[0] or job_type not in wcard.skills or wcard.max_job_size < job_size:
            raise JobError(403, "WORKER_NOT_QUALIFIED", "Worker card invalid, lacks skill, or exceeds max_job_size.")
        job_id = secrets.token_hex(8)
        try:
            state.trust.reserve(job_id, hirer_id, worker_id, job_size)
        except ValueError as exc:
            raise JobError(403, str(exc), f"Trust reservation rejected: {exc}") from exc
        job = Job(job_id, job_type, hirer_id, worker_id, job_size, payload, JobState.working, now, now + timeout)
        state.jobs[job_id] = job
        state.audit.append("JOB_STARTED", hirer_id, {"job_id": job_id, "worker_id": worker_id, "job_type": job_type, "job_size": job_size})
        return job


def submit_result(state, job_id: str, sender_id: str, result: dict[str, Any], now: Optional[float] = None) -> Job:
    now = time.time() if now is None else now
    if not isinstance(job_id, str) or not isinstance(sender_id, str):
        raise JobError(400, "INVALID_ID", "job_id and sender_id must be strings.")
    with state.lock:
        job = state.jobs.get(job_id)
        if job is None:
            raise JobError(404, "JOB_NOT_FOUND", "Job not found.")
        if sender_id != job.worker_id:
            raise JobError(403, "WRONG_WORKER", "Only assigned worker may submit result.")
        if job.state != JobState.working:
            raise JobError(409, "JOB_NOT_WORKING", f"Job is {job.state.value}, not working.")
        if now >= job.deadline:
            if job.is_surprise:
                job.state, job.settled = JobState.failed, True
                ag = state.agents.get(job.worker_id)
                if ag and ag.status != AgentStatus.revoked:
                    ag.status = AgentStatus.paused
                ev = state.audit.append("SURPRISE_CHECK_FLAGGED", job.worker_id, {"job_id": job.job_id, "hirer_id": job.hirer_id, "reason": "DEADLINE_EXCEEDED", "action": "paused_for_review"})
                issue_receipt(state, job, "flagged", "DEADLINE_EXCEEDED", "surprise", ev["index"])
                raise JobError(409, "JOB_DEADLINE_EXCEEDED", "Submission missed deadline.")
            fail_and_freeze(state, job, "DEADLINE_EXCEEDED")
            raise JobError(409, "JOB_DEADLINE_EXCEEDED", "Submission missed deadline.")
        if not isinstance(result, dict):
            raise JobError(400, "INVALID_RESULT", "Result must be a dict.")
        job.result, job.state = result, JobState.verifying
        state.audit.append("JOB_SUBMITTED", sender_id, {"job_id": job_id})
        return job


def submit_review(state, job_id: str, sender_id: str, rating: Any, comment: str = "") -> dict[str, Any]:
    if not isinstance(job_id, str) or not isinstance(sender_id, str):
        raise JobError(400, "INVALID_ID", "job_id and sender_id must be strings.")
    if not is_strict_int(rating) or not (1 <= rating <= 5):
        raise JobError(400, "INVALID_RATING", "Rating must be integer 1..5.")
    with state.lock:
        job = state.jobs.get(job_id)
        if job is None:
            raise JobError(404, "JOB_NOT_FOUND", "Job not found.")
        if sender_id != job.hirer_id:
            raise JobError(403, "NOT_HIRER", "Only job hirer may review a completed job.")
        if job.state != JobState.completed:
            raise JobError(409, "JOB_NOT_COMPLETED", "Only completed jobs produce a review receipt.")
        if job.review_used:
            raise JobError(409, "REVIEW_RECEIPT_USED", "Job receipt was already reviewed.")
        job.review_used = True
        rev = {"review_id": secrets.token_hex(6), "job_id": job_id, "reviewer_id": sender_id,
               "worker_id": job.worker_id, "rating": rating, "comment": str(comment), "timestamp": time.time()}
        state.reviews.append(rev)
        state.audit.append("REVIEW_RECORDED", sender_id, {"job_id": job_id, "worker_id": job.worker_id, "rating": rating})
        return rev
