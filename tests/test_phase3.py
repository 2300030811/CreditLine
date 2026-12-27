import itertools
import random
import threading
import pytest

from creditline.config import HUMAN_ROOT_ID
from creditline.flow import layered_max_flow_3hop
from creditline.trust import TrustEngine


def _brute_3hop_oracle(links, source, targets):
    """Independent brute-force oracle over all simple <=3-hop paths (small graphs)."""
    tset = set(targets) - {source}
    nodes = set(links) | {v for m in links.values() for v in m}
    paths = []
    for t in sorted(tset):
        if links.get(source, {}).get(t, 0) > 0:
            paths.append([(source, t)])
        for u in sorted(nodes - {source} - tset):
            if links.get(source, {}).get(u, 0) > 0 and links.get(u, {}).get(t, 0) > 0:
                paths.append([(source, u), (u, t)])
            for v in sorted(nodes - {source, u} - tset):
                if (links.get(source, {}).get(u, 0) > 0
                        and links.get(u, {}).get(v, 0) > 0
                        and links.get(v, {}).get(t, 0) > 0):
                    paths.append([(source, u), (u, v), (v, t)])
    if not paths:
        return 0
    best = 0
    rem = {(u, v): c for u, m in links.items() for v, c in m.items() if c > 0}

    def dfs(idx, total):
        nonlocal best
        if idx == len(paths):
            best = max(best, total)
            return
        p = paths[idx]
        cap = min(rem.get(e, 0) for e in p)
        for amt in range(cap + 1):
            for e in p:
                rem[e] -= amt
            dfs(idx + 1, total + amt)
            for e in p:
                rem[e] += amt

    dfs(0, 0)
    return best


def test_3hop_max_flow_matches_brute_force_oracle():
    tricky = {"H": {"A": 1, "C": 1}, "A": {"T": 1, "B": 1}, "B": {"T": 1}, "C": {"A": 1}}
    assert layered_max_flow_3hop(tricky, "H", {"T"}) == 2 and layered_max_flow_3hop(tricky, "H", {"T", "H"}) == 2
    cycle = {"H": {"A": 2}, "A": {"B": 2}, "B": {"A": 2, "T": 2}}
    assert layered_max_flow_3hop(cycle, "H", {"T"}) == _brute_3hop_oracle(cycle, "H", {"T"}) == 2
    intra = {"H": {"A": 3}, "A": {"T1": 2}, "T1": {"T2": 3}, "T2": {"T1": 1}}
    assert layered_max_flow_3hop(intra, "H", {"T1", "T2"}) == _brute_3hop_oracle(intra, "H", {"T1", "T2"}) == 2

    rng, nodes, tested = random.Random(42), ["H", "A", "B", "C", "D"], 0
    while tested < 15:
        links = {}
        for u, v in itertools.permutations(nodes, 2):
            if rng.random() < 0.4:
                links.setdefault(u, {})[v] = rng.randint(1, 2)
        if sum(len(m) for m in links.values()) > 9:
            continue
        tset = {rng.choice(nodes[1:]) for _ in range(rng.randint(1, 2))}
        assert layered_max_flow_3hop(links, "H", tset) == _brute_3hop_oracle(links, "H", tset)
        tested += 1
    assert tested == 15


def test_hirer_routing_enforced():
    t = TrustEngine()
    t.vouch(HUMAN_ROOT_ID, "PA", 30)
    t.vouch(HUMAN_ROOT_ID, "PB", 30)
    t.vouch("PB", "W", 10)
    assert t.effective_limit("W") == 10
    assert t.hire_capacity("PA", "W") == 0
    assert t.hire_capacity("PB", "W") == 10
    with pytest.raises(ValueError, match="INSUFFICIENT_TRUST_LIMIT"):
        t.reserve("j1", "PA", "W", 4)


def test_honest_climb_and_long_con_relational_failure():
    t = TrustEngine()
    t.vouch(HUMAN_ROOT_ID, "P", 30); t.vouch(HUMAN_ROOT_ID, "P2", 30); t.vouch("P2", "W", 5)
    for i, (sz, want) in enumerate(zip([2, 2, 4, 2], [2, 4, 8, 10])):
        t.reserve(f"j{i}", "P", "W", sz); t.settle_success(f"j{i}")
        assert t.hire_capacity("P", "W") == want
    assert t.probation_budget == 10

    t2 = TrustEngine()
    t2.vouch(HUMAN_ROOT_ID, "P", 30); t2.vouch(HUMAN_ROOT_ID, "P2", 30); t2.vouch("P2", "W", 5)
    for i, sz in enumerate([2, 2, 4]):
        t2.reserve(f"c{i}", "P", "W", sz); t2.settle_success(f"c{i}")
    assert t2.hire_capacity("P", "W") == 8
    t2.reserve("sabotage", "P", "W", 4); t2.settle_failure("sabotage")
    assert t2.hire_capacity("P", "W") == 0 and t2.links[HUMAN_ROOT_ID]["P"] == 26
    assert t2.links["P2"]["W"] == 5 and not t2.can_use_probation("W", 2)


def test_sybil_rings_and_compromised_fake_blast_radius():
    for count in (10, 100, 1000):
        t, fakes = TrustEngine(), [f"f{i}" for i in range(count)]
        t.vouch(HUMAN_ROOT_ID, "P", 30)
        for i, f in enumerate(fakes):
            t.vouch(f, fakes[(i + 1) % count], 30)
        assert t.effective_limit(fakes[0]) == 0 and t.blast_radius(fakes) == 0
    t, fakes = TrustEngine(), [f"f{i}" for i in range(1000)]
    t.vouch(HUMAN_ROOT_ID, "P", 30); t.vouch("P", fakes[0], 4)
    for f in fakes[1:]:
        t.vouch(fakes[0], f, 30)
    assert t.blast_radius(fakes) == 4


def test_concurrency_double_settlement_and_break_tests():
    t = TrustEngine()
    t.vouch(HUMAN_ROOT_ID, "P", 30)
    t.vouch("P", "W", 8)
    wins, lock = [], threading.Lock()

    def worker(i):
        try:
            t.reserve(f"cj{i}", "P", "W", 4)
            with lock:
                wins.append(f"cj{i}")
        except ValueError:
            pass

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(wins) == 2
    t.settle_success(wins[0])
    with pytest.raises(ValueError, match="ALREADY_SETTLED"):
        t.settle_success(wins[0])
    t.settle_human_stop(wins[1])
    assert t.links[HUMAN_ROOT_ID]["P"] == 30 and t.hire_capacity("P", "W") == 12
    t.reserve("sib_a", "P", "W", 4); t.reserve("sib_b", "P", "W", 2)
    t.settle_failure("sib_a"); t.settle_human_stop("sib_b", restore_worker_link=False)
    assert t.hire_capacity("P", "W") == 0 and t.links[HUMAN_ROOT_ID]["P"] == 26
    for fn in (lambda: t.vouch("P", "P", 5), lambda: t.vouch("P", "W", -1), lambda: t.reserve("bad", "P", "P", 2)):
        with pytest.raises(ValueError):
            fn()
