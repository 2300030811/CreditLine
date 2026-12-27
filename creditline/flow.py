"""Exact bounded-hop (<=3-hop) max-flow over a 4-layer DAG with zero HTTP imports."""

from collections import deque
from typing import Iterable


def _add_edge(cap: dict, u, v, w: int) -> None:
    if w <= 0:
        return
    cap.setdefault(u, {})[v] = cap.get(u, {}).get(v, 0) + w
    cap.setdefault(v, {}).setdefault(u, 0)


def layered_max_flow_3hop(links: dict[str, dict[str, int]], source: str, target_set: Iterable[str]) -> int:
    """Compute exact max-flow from source to target_set using only simple <=3-hop paths."""
    targets = set(target_set) - {source}
    if not targets:
        return 0
    src, sink = ("S",), ("T",)
    cap: dict = {}

    src_out = links.get(source, {})
    _add_edge(cap, src, sink, sum(c for t, c in src_out.items() if t in targets and c > 0))
    first_hop = {u: c for u, c in src_out.items() if u != source and u not in targets and c > 0}
    total_src = sum(first_hop.values())
    if total_src == 0 and cap.get(src, {}).get(sink, 0) == 0:
        return 0

    inf = total_src + 1
    out_added: set[str] = set()
    for u, c in first_hop.items():
        _add_edge(cap, src, ("I", u), c)
        u_out = links.get(u, {})
        to_sink_u = sum(w for t, w in u_out.items() if t in targets and w > 0)
        if to_sink_u > 0:
            _add_edge(cap, ("I", u), ("O", u), inf)
            if u not in out_added:
                _add_edge(cap, ("O", u), sink, to_sink_u)
                out_added.add(u)
        for v, w in u_out.items():
            if v == source or v == u or v in targets or w <= 0:
                continue
            to_sink_v = sum(k for t, k in links.get(v, {}).items() if t in targets and k > 0)
            if to_sink_v <= 0:
                continue
            _add_edge(cap, ("I", u), ("O", v), w)
            if v not in out_added:
                _add_edge(cap, ("O", v), sink, to_sink_v)
                out_added.add(v)

    flow = 0
    while True:
        parent = {src: None}
        q = deque([src])
        while q and sink not in parent:
            cur = q.popleft()
            for nxt, rem in cap.get(cur, {}).items():
                if rem > 0 and nxt not in parent:
                    parent[nxt] = cur
                    q.append(nxt)
        if sink not in parent:
            break
        bottleneck = inf + cap[src].get(sink, 0)
        node = sink
        while node != src:
            prev = parent[node]
            bottleneck = min(bottleneck, cap[prev][node])
            node = prev
        node = sink
        while node != src:
            prev = parent[node]
            cap[prev][node] -= bottleneck
            cap[node][prev] += bottleneck
            node = prev
        flow += bottleneck
    return flow


def upstream_2hop(links: dict[str, dict[str, int]], hirer_id: str, worker_id: str, source: str) -> int:
    src_map = links.get(source, {})
    return src_map.get(hirer_id, 0) + sum(
        min(c, links.get(x, {}).get(hirer_id, 0))
        for x, c in src_map.items()
        if x not in {source, hirer_id, worker_id} and c > 0
    )


def deduct_hirer_path(links: dict[str, dict[str, int]], set_cap, hirer_id: str, worker_id: str, amount: int, source: str) -> list[tuple[str, str, int]]:
    def cap(u: str, v: str) -> int:
        return links.get(u, {}).get(v, 0)

    deds: list[tuple[str, str, int]] = [(hirer_id, worker_id, amount)]
    set_cap(hirer_id, worker_id, cap(hirer_id, worker_id) - amount)
    if hirer_id == source:
        return deds
    rem = amount
    take = min(rem, cap(source, hirer_id))
    if take > 0:
        set_cap(source, hirer_id, cap(source, hirer_id) - take)
        deds.append((source, hirer_id, take))
        rem -= take
    for x in sorted(links.get(source, {})):
        if rem == 0 or x in {source, hirer_id, worker_id}:
            continue
        take = min(rem, cap(source, x), cap(x, hirer_id))
        if take > 0:
            set_cap(source, x, cap(source, x) - take)
            set_cap(x, hirer_id, cap(x, hirer_id) - take)
            deds.extend([(source, x, take), (x, hirer_id, take)])
            rem -= take
    return deds
