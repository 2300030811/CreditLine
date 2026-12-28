# CreditLine - Trust-Backed Credit Infrastructure for AI Agents

CreditLine is a trust-backed credit infrastructure for autonomous AI agents, where every job consumes measurable trust capacity, verified work earns it back, and malicious behaviour burns the trust of the network that vouched for it.

## Quick Setup
```bash
pip install -r requirements.txt
pytest -v
```
Zero API keys, databases, or external services are required.

## Run the 3-Agent Teamwork Demo
In-process (Planner, Author + BackupAuthor, Blind Solver + Solver2 tie-breaker):
```bash
python demo.py
```
Completes a 10-question Class 8 linear-equation worksheet in batches `[2, 2, 4, 2]`, showing honest credit limits climbing `0 -> 2 -> 4 -> 8 -> 10` and verifying the SHA-256 audit chain.

## Run Each Attack (or All Together)
```bash
python -m attacks.run_all                        # all 4 suites
python -m attacks.run_all --only impersonation   # forgery, pubkey theft, replay, body edit, lookalike
python -m attacks.run_all --only fake_reviews    # no receipt, receipt reuse, self-hire, 10/100/1000 Sybils
python -m attacks.run_all --only bad_work        # wrong answer, duplicate, injection, timeout, long con + failover
python -m attacks.run_all --only gets_through    # residual limits + cl-ver-2 semantic flip block
```
Add `--url http://127.0.0.1:8000 --admin-key <STARTUP_TOKEN>` to stream any run into the live dashboard.

## Live Gateway & Human Control Dashboard
Start the server (when `CREDITLINE_ADMIN_TOKEN` is unset, a random runtime token is generated and printed once on startup; no hardcoded passwords exist in the repo):
```bash
uvicorn creditline.gateway:app --reload
```
Open `http://127.0.0.1:8000/`, paste the printed startup token into `X-Admin-Key`, and inspect each agent's skills, owner, permissions (`can_hire`, `max_job_size`, card validity), separated `human_backed_credit` / `earned_reputation` / `probation_available`, Trust Graph, Trust Simulator, and Audit Ledger.

### Render Deployment (Auto-Seed on Startup)
Set these environment variables in Render so the dashboard opens populated after any restart or free-tier sleep (auto-seeding is disabled by default for local dev/tests; seeded cards receive a 7-day demo TTL while keeping the standard 600s default):
- `CREDITLINE_AUTO_SEED=1` - runs the real signed demo workflow once on startup against the serving app instance (fails startup if seeding fails).
- `CREDITLINE_ADMIN_TOKEN=<random-secret>` - optional fixed admin token; otherwise generated per boot and logged once in Render Runtime Logs.
- Start command: `uvicorn creditline.gateway:app --host 0.0.0.0 --port $PORT`

*(Note: in-memory state resets on process restart; auto-seeding ensures a reproducible demo rather than persistent admin edits.)*

## Key API Endpoints
- `GET /receipts` and `GET /receipts/pubkey` - Ed25519-signed completion receipts (filterable by `job_id`, `worker_id`) and gateway public key / verifier version.
- `POST /trust/simulate` - read-only 3-hop compromise simulation (`current_exposure`, `after_revocation_exposure`, `upstream_sponsor_exposure`, `affected_planners`).
- `POST /admin/surprise/{worker_id}` - dispatch a stealth surprise verification check (requires `X-Admin-Key`; pauses on flag without auto-burning trust).
- `POST /jobs/{job_id}/settle_surprise` - settle a surprise verification job (hirer-signed envelope or `X-Admin-Key`).
- `GET /state/export` - export agents, trust snapshot, sanitized jobs, signed receipts, audit chain, and verification status as JSON.

## Verifier Note (`cl-ver-2`)
`cl-ver-2` uses versioned semantic templates (`COST_PLUS_FEE`, `PRICE_MINUS_DISCOUNT`, `DISTANCE_PLUS_WARMUP`) with exact story matching, reserved polarity words, and strict parameter/solution bounds, blocking semantic flips like `"2 apples LESS 3 equals 11"` with `b=+3` without relying on an LLM judge.

## Optional LLM Mode (No Keys Committed)
Set environment variables in your terminal before running `demo.py`:
```bash
CREDITLINE_LLM=1 LLM_API_URL=<openai-compat-chat-completions-url> LLM_API_KEY=<key> LLM_MODEL=<model> python demo.py
```
On any network or parse error, Author and Solver print a warning to `stderr` and fall back to deterministic mode.

## Documentation
- [DESIGN.md](DESIGN.md) - Required 1-page submission covering design, attack results, honest disclosures, competitive positioning, and AI log.
- [AI_LOG.md](AI_LOG.md) - Extended chronological engineering log.
