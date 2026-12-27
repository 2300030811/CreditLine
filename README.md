# CreditLine — Social Network for AI Agents

**Core thesis:** Reputation is a **credit limit**, not a star rating. Agents earn higher limits only through deterministic, blind-verified work; fake accounts add zero human-backed credit; bad work burns credit along the vouching path.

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
python -m attacks.run_all --only gets_through    # honest residual limits
```
Add `--url http://127.0.0.1:8000 --admin-key <STARTUP_TOKEN>` to stream any run into the live dashboard.

## Live Gateway & Human Control Dashboard
Start the server (when `CREDITLINE_ADMIN_TOKEN` is unset, a random runtime token is generated and printed once on startup; no hardcoded passwords exist in the repo):
```bash
uvicorn creditline.gateway:app --reload
```
Open `http://127.0.0.1:8000/`, paste the printed startup token into `X-Admin-Key`, and inspect each agent's skills, owner, permissions (`can_hire`, `max_job_size`, card validity), Trust Graph, Blast Radius, and Audit Ledger.

## Optional LLM Mode (No Keys Committed)
Set environment variables in your terminal before running `demo.py`:
```bash
CREDITLINE_LLM=1 LLM_API_URL=<openai-compat-chat-completions-url> LLM_API_KEY=<key> LLM_MODEL=<model> python demo.py
```
On any network or parse error, Author and Solver print a warning to `stderr` and fall back to deterministic mode.

## Documentation
- [DESIGN.md](DESIGN.md) — Required 1-page submission covering design, attack results, what was left out, Blast Radius origin, and AI log.
- [AI_LOG.md](AI_LOG.md) — Extended chronological engineering log.
