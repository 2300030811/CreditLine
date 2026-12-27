"""One-command attack runner: python -m attacks.run_all [--url http://127.0.0.1:8000]."""

import argparse
import os
import secrets

import httpx
from fastapi.testclient import TestClient

from attacks import bad_work, fake_reviews, gets_through, impersonation
from creditline.gateway import create_app


def _print_table(title: str, rows: list[dict]) -> None:
    print(f"\n=== {title} ===")
    print(f"{'Attack Vector':42s} | {'Network Response':40s} | {'Victim':12s} | {'Attacker':18s} | Sponsor")
    print("-" * 130)
    for r in rows:
        print(f"{r['attack'][:42]:42s} | {r['response'][:40]:40s} | {r['victim']:12s} | {r['attacker']:18s} | {r['sponsor']}")


def run_all(base_url: str | None = None, admin_key: str | None = None, only: str | None = None) -> dict[str, list[dict]]:
    token = admin_key or os.environ.get("CREDITLINE_ADMIN_TOKEN") or secrets.token_urlsafe(18)
    client = httpx.Client(base_url=base_url, timeout=15) if base_url else TestClient(create_app(admin_token=token))
    hdr = {"X-Admin-Key": token}
    all_suites = [
        ("impersonation", "1. IMPERSONATION ATTACKS", impersonation.run),
        ("fake_reviews", "2. FAKE REVIEWS & SYBIL RINGS", fake_reviews.run),
        ("bad_work", "3. BAD WORK & LONG CON + FAILOVER", bad_work.run),
        ("gets_through", "4. HONEST LIMITS (WHAT GETS THROUGH)", gets_through.run),
    ]
    selected = [(title, fn(client, hdr)) for key, title, fn in all_suites if only is None or key == only]
    for title, rows in selected:
        _print_table(title, rows)
    return {title: rows for title, rows in selected}


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--url", default=None)
    p.add_argument("--admin-key", default=None)
    p.add_argument("--only", choices=["impersonation", "fake_reviews", "bad_work", "gets_through"], default=None)
    args = p.parse_args()
    run_all(args.url, args.admin_key, args.only)
