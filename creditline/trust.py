"""Pure-Python credit-limit trust engine with atomic reservations and blast radius."""

import threading
from dataclasses import dataclass, field
from typing import Iterable

from creditline.config import (HUMAN_ROOT_ID, INITIAL_PLANNER_VOUCH, MAX_LINK_CAPACITY,
                               PROBATION_BUDGET_INITIAL, PROBATION_MAX_JOB_SIZE)
from creditline.flow import deduct_hirer_path, layered_max_flow_3hop, upstream_2hop

@dataclass
class Reservation:
    job_id: str
    hirer_id: str
    worker_id: str
    amount: int
    edge_deductions: list[tuple[str, str, int]] = field(default_factory=list)
    is_probation: bool = False
    settled: bool = False


class TrustEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.links: dict[str, dict[str, int]] = {}
        self.reservations: dict[str, Reservation] = {}
        self.earned_reputation: dict[str, int] = {}
        self.probation_budget = PROBATION_BUDGET_INITIAL
        self.probation_banned: set[str] = set()
        self.revoked_agents: set[str] = set()
        self.human_vouched: set[str] = set()

    def reset(self) -> None:
        with self._lock:
            self.links.clear()
            self.reservations.clear()
            self.earned_reputation.clear()
            self.probation_budget = PROBATION_BUDGET_INITIAL
            self.probation_banned.clear()
            self.revoked_agents.clear()
            self.human_vouched.clear()

    def is_revoked(self, agent_id: str) -> bool:
        with self._lock:
            return agent_id in self.revoked_agents

    def is_human_vouched(self, agent_id: str) -> bool:
        with self._lock:
            return agent_id in self.human_vouched

    def get_reservation(self, job_id: str) -> Reservation | None:
        with self._lock:
            return self.reservations.get(job_id)

    def _cap(self, u: str, v: str) -> int:
        return self.links.get(u, {}).get(v, 0)

    def _set_cap(self, u: str, v: str, val: int) -> None:
        if val <= 0:
            if u in self.links:
                self.links[u].pop(v, None)
        else:
            self.links.setdefault(u, {})[v] = val

    def vouch(self, from_id: str, to_id: str, amount: int) -> int:
        if from_id == to_id:
            raise ValueError("SELF_VOUCH_FORBIDDEN")
        if type(amount) is not int or amount < 0:
            raise ValueError("INVALID_AMOUNT")
        capped = min(amount, INITIAL_PLANNER_VOUCH if from_id == HUMAN_ROOT_ID else MAX_LINK_CAPACITY)
        with self._lock:
            self._set_cap(from_id, to_id, capped)
            if from_id == HUMAN_ROOT_ID:
                if capped:
                    self.human_vouched.add(to_id)
                else:
                    self.human_vouched.discard(to_id)
            return capped

    def effective_limit(self, agent_id: str, source: str = HUMAN_ROOT_ID) -> int:
        with self._lock:
            return layered_max_flow_3hop(self.links, source, {agent_id})

    def blast_radius(self, target_ids: Iterable[str], source: str = HUMAN_ROOT_ID) -> int:
        with self._lock:
            return layered_max_flow_3hop(self.links, source, set(target_ids))

    def _hire_cap(self, hirer_id: str, worker_id: str, source: str) -> int:
        direct = self._cap(hirer_id, worker_id)
        return direct if hirer_id == source else min(upstream_2hop(self.links, hirer_id, worker_id, source), direct)

    def hire_capacity(self, hirer_id: str, worker_id: str, source: str = HUMAN_ROOT_ID) -> int:
        with self._lock:
            return self._hire_cap(hirer_id, worker_id, source)

    def _can_prob(self, agent_id: str, amount: int) -> bool:
        return (type(amount) is int and 0 < amount <= PROBATION_MAX_JOB_SIZE
                and agent_id not in self.probation_banned and self.probation_budget >= amount)

    def can_use_probation(self, agent_id: str, amount: int) -> bool:
        with self._lock:
            return self._can_prob(agent_id, amount)

    def available_probation(self, agent_id: str) -> int:
        with self._lock:
            if agent_id in self.probation_banned:
                return 0
            return min(PROBATION_MAX_JOB_SIZE, self.probation_budget)

    def get_earned_reputation(self, agent_id: str) -> int:
        with self._lock:
            return self.earned_reputation.get(agent_id, 0)

    def reserve(self, job_id: str, hirer_id: str, worker_id: str, amount: int, source: str = HUMAN_ROOT_ID) -> Reservation:
        if hirer_id == worker_id:
            raise ValueError("SELF_HIRE_FORBIDDEN")
        if type(amount) is not int or amount <= 0:
            raise ValueError("INVALID_AMOUNT")
        with self._lock:
            if job_id in self.reservations:
                raise ValueError("DUPLICATE_JOB_ID")
            if self._hire_cap(hirer_id, worker_id, source) >= amount:
                deds = deduct_hirer_path(self.links, self._set_cap, hirer_id, worker_id, amount, source)
                res = Reservation(job_id, hirer_id, worker_id, amount, deds)
            elif self._can_prob(worker_id, amount):
                self.probation_budget -= amount
                res = Reservation(job_id, hirer_id, worker_id, amount, is_probation=True)
            else:
                raise ValueError("INSUFFICIENT_TRUST_LIMIT")
            self.reservations[job_id] = res
            return res

    def _take_unsettled(self, job_id: str) -> Reservation:
        res = self.reservations.get(job_id)
        if res is None:
            raise ValueError("RESERVATION_NOT_FOUND")
        if res.settled:
            raise ValueError("ALREADY_SETTLED")
        res.settled = True
        return res

    def _restore(self, res: Reservation, restore_worker_link: bool = True) -> None:
        if res.is_probation:
            self.probation_budget += res.amount
        else:
            for u, v, amt in res.edge_deductions:
                if u in self.revoked_agents or v in self.revoked_agents:
                    continue
                if restore_worker_link or not (u == res.hirer_id and v == res.worker_id):
                    ceil = INITIAL_PLANNER_VOUCH if u == HUMAN_ROOT_ID else MAX_LINK_CAPACITY
                    self._set_cap(u, v, min(ceil, self._cap(u, v) + amt))

    def settle_success(self, job_id: str) -> None:
        with self._lock:
            res = self._take_unsettled(job_id)
            self._restore(res, restore_worker_link=True)
            if res.hirer_id not in self.revoked_agents and res.worker_id not in self.revoked_agents:
                self._set_cap(res.hirer_id, res.worker_id, min(MAX_LINK_CAPACITY, self._cap(res.hirer_id, res.worker_id) + res.amount))
            if res.worker_id not in self.revoked_agents:
                self.earned_reputation[res.worker_id] = self.earned_reputation.get(res.worker_id, 0) + res.amount

    def settle_failure(self, job_id: str) -> None:
        with self._lock:
            res = self._take_unsettled(job_id)
            self._set_cap(res.hirer_id, res.worker_id, 0)
            self.earned_reputation.pop(res.worker_id, None)
            self.probation_banned.add(res.worker_id)

    def settle_human_stop(self, job_id: str, restore_worker_link: bool = True) -> None:
        with self._lock:
            self._restore(self._take_unsettled(job_id), restore_worker_link=restore_worker_link)

    def wipe_agent(self, agent_id: str) -> None:
        with self._lock:
            self.links.pop(agent_id, None)
            for src_map in self.links.values():
                src_map.pop(agent_id, None)
            self.earned_reputation.pop(agent_id, None)
            self.probation_banned.add(agent_id)
            self.revoked_agents.add(agent_id)
            self.human_vouched.discard(agent_id)

    def simulate_compromise(self, target_ids: Iterable[str], source: str = HUMAN_ROOT_ID) -> dict:
        with self._lock:
            targets = sorted(set(target_ids) - {source})
            tset = set(targets)
            current = layered_max_flow_3hop(self.links, source, tset)
            # Prune targets completely to verify zero residual flow after revocation.
            pruned = {
                u: {v: c for v, c in m.items() if v not in tset}
                for u, m in self.links.items()
                if u not in tset
            }
            after_revoke = layered_max_flow_3hop(pruned, source, tset)
            # Drop direct source->target edges to isolate exposure carried by intermediate sponsors.
            indirect = {
                u: ({v: c for v, c in m.items() if v not in tset} if u == source else dict(m))
                for u, m in self.links.items()
            }
            upstream_exposure = layered_max_flow_3hop(indirect, source, tset)
            src_out = self.links.get(source, {})
            direct_to_targets = {
                p: sum(c for t, c in m.items() if t in tset and c > 0)
                for p, m in self.links.items()
                if p != source and p not in tset
            }
            planners_set: set[str] = set()
            for u, cu in src_out.items():
                if u == source or u in tset or cu <= 0:
                    continue
                if direct_to_targets.get(u, 0) > 0:
                    planners_set.add(u)
                for v, cv in self.links.get(u, {}).items():
                    if v == source or v == u or v in tset or cv <= 0:
                        continue
                    if direct_to_targets.get(v, 0) > 0:
                        planners_set.add(u)
                        planners_set.add(v)
            affected_planners = [
                {
                    "agent_id": p,
                    "direct_to_targets": direct_to_targets.get(p, 0),
                    "human_limit": layered_max_flow_3hop(self.links, source, {p}),
                }
                for p in sorted(planners_set)
            ]
            per_target = [
                {
                    "agent_id": tid,
                    "human_backed_credit": layered_max_flow_3hop(self.links, source, {tid}),
                    "earned_reputation": self.earned_reputation.get(tid, 0),
                    "probation_available": 0 if tid in self.probation_banned else min(PROBATION_MAX_JOB_SIZE, self.probation_budget),
                }
                for tid in targets
            ]
            return {
                "targets": targets,
                "current_exposure": current,
                "after_revocation_exposure": after_revoke,
                "upstream_sponsor_exposure": upstream_exposure,
                "affected_planners": affected_planners,
                "per_target": per_target,
            }

    def refill_probation(self, amount: int) -> int:
        if type(amount) is not int or amount <= 0:
            raise ValueError("INVALID_AMOUNT")
        with self._lock:
            self.probation_budget += amount
            return self.probation_budget

    def snapshot(self) -> dict:
        with self._lock:
            unsettled = [r for r in self.reservations.values() if not r.settled]
            active_prob = sum(1 for r in unsettled if r.is_probation)
            return {
                "links": {u: dict(m) for u, m in self.links.items() if m},
                "probation_budget": self.probation_budget,
                "probation_banned": sorted(self.probation_banned),
                "active_reservations": len(unsettled),
                "active_human_reservations": len(unsettled) - active_prob,
                "active_probation_reservations": active_prob,
                "earned_reputation": dict(self.earned_reputation),
            }
