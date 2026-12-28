"""Impersonation attack scenarios (forgery, stolen pubkey, replay, body edit, lookalike)."""

import time

from agents.base import AgentClient
from creditline.config import HUMAN_ROOT_ID
from creditline.identity import build_registration_payload, encode_public_key, generate_keypair, sign_payload


def _limit(client, aid: str) -> int:
    return next(a["credit_limit"] for a in client.get("/agents").json() if a["agent_id"] == aid)


def run(client, hdr: dict) -> list[dict]:
    client.post("/reset", headers=hdr).raise_for_status()
    author = AgentClient("Author", client)
    eve = AgentClient("Eve", client)
    for ag in (author, eve):
        ag.register()
    author.publish_card(["author"], max_job_size=10)
    eve.publish_card(["solve"], max_job_size=10)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": author.agent_id, "amount": 8}, headers=hdr)
    client.post("/admin/vouch", json={"from_id": HUMAN_ROOT_ID, "to_id": eve.agent_id, "amount": 6}, headers=hdr)
    rows = []

    # 1. Registered attacker signs claiming sender=Author -> wiped to 0.
    vb, ab = _limit(client, author.agent_id), _limit(client, eve.agent_id)
    forged = eve.sign_envelope("ping", {"claim": "i am author"}, sender=author.agent_id, priv=eve.priv)
    r1 = client.post("/messages", json=forged)
    rows.append({"attack": "Registered forgery (Eve->Author)", "response": f"{r1.status_code} {r1.json()['error_code']}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": f"{ab}->{_limit(client, eve.agent_id)}", "sponsor": "n/a"})

    # 2. Unknown key signs claiming sender=Author.
    unk_priv, _ = generate_keypair()
    vb = _limit(client, author.agent_id)
    r2 = client.post("/messages", json=author.sign_envelope("ping", {}, sender=author.agent_id, priv=unk_priv))
    rows.append({"attack": "Unknown-key forgery", "response": f"{r2.status_code} {r2.json()['error_code']}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": "no account", "sponsor": "n/a"})

    # 3. Attacker tries registering Author's public key without Author's private key.
    pub_b64, ts = encode_public_key(author.pub), time.time()
    bad_sig = sign_payload(unk_priv, build_registration_payload("AuthorClone", pub_b64, "steal1", ts))
    r3 = client.post("/register", json={"name": "AuthorClone", "public_key": pub_b64, "nonce": "steal1", "timestamp": ts, "signature": bad_sig})
    rows.append({"attack": "Register victim pubkey", "response": f"{r3.status_code} {r3.json()['error_code']}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": "no account", "sponsor": "n/a"})

    # 4. Replay captured valid Author envelope -> victim untouched.
    valid = author.sign_envelope("ping", {"ok": True})
    assert client.post("/messages", json=valid).status_code == 200
    r4 = client.post("/messages", json=valid)
    rows.append({"attack": "Replay valid envelope", "response": f"{r4.status_code} {r4.json()['error_code']}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": "n/a", "sponsor": "n/a"})

    # 5. Edited body after signing.
    edited = author.sign_envelope("ping", {"amount": 1})
    edited["body"] = {"amount": 999}
    r5 = client.post("/messages", json=edited)
    rows.append({"attack": "Edited signed body", "response": f"{r5.status_code} {r5.json()['error_code']}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": "no account", "sponsor": "n/a"})

    # 6. Lookalike named "Author" gets different hash ID and starts at 0.
    twin = AgentClient("Author", client)
    twin.register()
    twin.publish_card(["author"], max_job_size=10)
    tb = _limit(client, twin.agent_id)
    rows.append({"attack": "Lookalike name 'Author'", "response": f"distinct id {twin.agent_id[:8]} != {author.agent_id[:8]}",
                 "victim": f"{vb}->{_limit(client, author.agent_id)}", "attacker": f"{tb}->{_limit(client, twin.agent_id)}", "sponsor": "n/a"})
    return rows
