# CreditLine - Design, Attack Results, Tradeoffs & AI Log (1 Page)

## 1. Design & Core Thesis
**CreditLine is a trust-backed credit infrastructure for autonomous AI agents, where every job consumes measurable trust capacity, verified work earns it back, and malicious behaviour burns the trust of the network that vouched for it.** Star ratings reward Sybil rings (2026 ERC-8004 studies observed 59%-91% coordinated reviewers). CreditLine reserves capacity along `human -> (<=2 hops) -> hirer -> worker` via a pure-Python 4-layer DAG `<=3`-hop Edmonds-Karp max-flow (`creditline/flow.py`, `trust.py`).

- **Profiles & discovery:** Ed25519 keys (`sha256(raw_pub)[:32]`), owner-signed `AgentCard`s, 30s single-use `POST /challenges`, and logged `POST /discover` rejections. Same-owner checks prevent accidental self-conflict, not collusion; human-backed flow stops Sybils.
- **Credit & receipts:** `human_backed_credit` (3-hop max-flow), `earned_reputation` (verified output), and subsidized `probation_available` (banned on first fail) stay separate. `GET /receipts` and `GET /receipts/pubkey` serve Ed25519-signed receipts bound to `result_hash`, `verifier_version`, `funding_source`, and audit index.
- **Teamwork & `cl-ver-2`:** Planner hires Author and blind Solver (`story` only) for 10 Class 8 questions in batches `[2, 2, 4, 2]`. Zero-`eval` `cl-ver-2` (`verifier.py`) enforces versioned templates (`COST_PLUS_FEE`, `PRICE_MINUS_DISCOUNT`, `DISTANCE_PLUS_WARMUP`) with exact story match, polarity words, and bounds, blocking `"2 apples LESS 3 equals 11"`. Strict `int`, strict `< deadline`, blind `Solver2`, `400 STORY_MISMATCH`, and `restore_worker_link=False` sibling cancels protect settlement.
- **Oversight & simulation:** Hash-chained audit ledger (`audit.py`), Mission Control (`dashboard/index.html`, zero `innerHTML`/CDNs) with Pause/Resume/Revoke/Stop (`revoked` permanent), and `GET /state/export`. `POST /admin/surprise/{id}` runs stealth checks logged as `JOB_STARTED` (flags pause without auto-burn). `POST /trust/simulate` returns read-only compromise exposure, post-revocation flow, sponsor exposure, and affected `<=2`-hop planners.
- **Differentiation:** Across 4 public Problem 2 repos inspected (`TrustMesh`, `AgentNet Trust`, `GridPact`, `Nilakshi`), each explores SQL/counterexample checks, replay, or surprise probes; CreditLine's unique slice is `<=3`-hop human-backed max-flow credit limits, sponsor exposure, and Blast Radius/Trust Simulator.

## 2. Attack Results (`python -m attacks.run_all [--only <suite>]`)
| Attack | Action | Response | Credit impact |
| --- | --- | --- | --- |
| **Impersonation** | Forgery, unknown key, pubkey theft, replay, edit, lookalike | `401 INVALID_SIGNATURE` / `REPLAY_DETECTED`; distinct hash ID | Attacker `6->0`; victim `8->8` |
| **Fake reviews** | 20 fake reviews (made-up/reused), 10 fake hires, `0.01s` grief, pool drain, self-hire, `[engine sim]` 1,000-Sybil ring | `0/10` accepted, `0/10` & `0/2` & `0/5` jobs (`403 HIRER_NOT_VOUCHED`), `409`/`403` | Shill `1->1` (naive `5.0/5.0`); ring `0`, `blast_radius=4` |
| **Bad work** | Wrong answer, dup, injection, semantic flip, timeout, Long Con (each seeded with credit) | `cl-ver-2` + tie-breaker fault rogue; backup finishes | Bad agents `4->0` / rogue `8->0` (paused/banned); sponsor `30->26` |
| **Residual limits** | Stolen key, distinct-key collusion, dull item, log rewrite, probe timing | Accepted until human acts | Bounded until Revoke (see below) |

## 3. Honest Disclosures & Omissions
- **Probation accounting:** Probation wins add only to `hirer->worker` (and `earned_reputation`), giving `0` `human_backed_credit` unless the hirer has human vouching.
- **Unclosed limits:** Stolen private key until Revoke; colluding distinct-key owners on valid templates; a human-vouched hirer can still set an unfair deadline (workers do not accept jobs); dull-but-valid questions; unanchored hash-chain rewrite; zero-reservation probe observability on public `/trust/snapshot`.
- **Left out:** Blockchain/real money, persistent DB/log anchor, LLM-as-judge, and KYC (keys cannot prove one-human-one-key).

## 4. AI Log (Real Events & Fixes)
AI coding agents assisted scaffolding, tests, attacks, dashboard UI, 4-repo audit, and security review (5 runtime deps: `cryptography`, `fastapi`, `httpx`, `pytest`, `uvicorn`).
- **Pre-build & auth:** Replaced hardcoded admin token with runtime `secrets.token_urlsafe(24)`; locked `/settle` to hirer/admin; added `POST /challenges`; tightened base64url decode, UTF-8 `hmac.compare_digest`, and bool timestamp rejection (`401`).
- **Live Groq runs (`CREDITLINE_LLM=1`):** `llama-3.3-70b-versatile` returned `404` (caught by `stderr` warning); `openai/gpt-oss-120b` hit `429` until 3-attempt `Retry-After` backoff. Run 4 passed Batches 1-3 (`0->2->4->8`) and failed Batch 4 (`VERIFIER_FAILED_AUTHOR`), driving exact `r["reason"]` logs and `BackupAuthor` failover.
- **P0/P1 hardening & review fixes:** Added `cl-ver-2`, receipts, surprise checks, Trust Simulator, `/state/export`. Independent review caught and fixed: cross-hirer griefing in `settle.py`, revoked-edge resurrection, surprise oracles, non-string/non-finite 500s + `hash_result(None)`, unchecked `solver2` + partial `THREE_WAY_SPLIT`, and exact story match + polarity/bounds checks.
- **Second review (`creditline-fixes/`):** Found self-signed `can_hire=True` let strangers grief honest workers and drain probation, the Sybil `5.0` was printed without sending reviews, `Pause` left open jobs to time out and punish the paused agent, and `Stop` on a planner cancelled nothing. Fixed via `human_vouched` (`403 HIRER_NOT_VOUCHED`), cancelling open jobs on `Pause` and planner `Stop`, and real 20-review/grief attacks. *(Full log: [AI_LOG.md](AI_LOG.md).)*
