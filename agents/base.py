"""Signed agent client supporting both in-process TestClient and live HTTP URLs."""

import secrets
import time
from typing import Any, Optional

from creditline.config import GATEWAY_ID
from creditline.identity import build_registration_payload, encode_public_key, generate_keypair, sign_payload
from creditline.registry import sign_agent_card, sign_challenge


class AgentClient:
    def __init__(self, name: str, client: Any, owner_keys: Optional[tuple] = None):
        self.name = name
        self.client = client
        self.priv, self.pub = generate_keypair()
        self.owner_priv, self.owner_pub = owner_keys or generate_keypair()
        self.agent_id: str = ""
        self.owner_id: str = ""

    def _nonce(self) -> str:
        return secrets.token_hex(8)

    def sign_envelope(self, msg_type: str, body: dict[str, Any], recipient: str = GATEWAY_ID,
                      sender: Optional[str] = None, priv: Any = None, nonce: Optional[str] = None,
                      ts: Optional[float] = None) -> dict[str, Any]:
        unsigned = {
            "sender": self.agent_id if sender is None else sender,
            "recipient": recipient,
            "msg_type": msg_type,
            "body": body,
            "nonce": self._nonce() if nonce is None else nonce,
            "timestamp": time.time() if ts is None else ts,
        }
        return {**unsigned, "signature": sign_payload(self.priv if priv is None else priv, unsigned)}

    def register(self) -> str:
        pub_b64, nonce, ts = encode_public_key(self.pub), self._nonce(), time.time()
        sig = sign_payload(self.priv, build_registration_payload(self.name, pub_b64, nonce, ts))
        r = self.client.post("/register", json={"name": self.name, "public_key": pub_b64, "nonce": nonce, "timestamp": ts, "signature": sig})
        r.raise_for_status()
        self.agent_id = r.json()["agent_id"]
        return self.agent_id

    def publish_card(self, skills: list[str], can_hire: bool = False, max_job_size: int = 10, ttl: float = 600) -> dict:
        card = sign_agent_card(self.owner_priv, self.agent_id, encode_public_key(self.owner_pub),
                               skills, can_hire, max_job_size, time.time() + ttl)
        self.owner_id = card.owner_id
        r = self.client.post("/cards", json=self.sign_envelope("card", card.model_dump()))
        r.raise_for_status()
        return r.json()

    def sign_challenge(self, challenge_nonce: str, issued_at: float) -> str:
        return sign_challenge(self.priv, self.agent_id, challenge_nonce, issued_at)

    def list_agents(self) -> list[dict[str, Any]]:
        r = self.client.get("/agents")
        r.raise_for_status()
        return r.json()

    def discover(self, required_skill: str, requested_size: int, agents_by_id: dict[str, "AgentClient"],
                 exclude_owner_ids: Optional[set[str]] = None) -> dict[str, Any]:
        cids = list(agents_by_id.keys())
        cr = self.client.post("/challenges", json=self.sign_envelope("challenges", {"candidate_ids": cids}))
        cr.raise_for_status()
        chals = cr.json()["challenges"]
        resps = {
            cid: {"challenge_nonce": ch["challenge_nonce"], "signature": agents_by_id[cid].sign_challenge(ch["challenge_nonce"], ch["issued_at"])}
            for cid, ch in chals.items() if cid in agents_by_id
        }
        body = {"required_skill": required_skill, "requested_size": requested_size,
                "exclude_owner_ids": sorted(exclude_owner_ids or ()), "challenge_responses": resps}
        r = self.client.post("/discover", json=self.sign_envelope("discover", body))
        r.raise_for_status()
        return r.json()

    def create_job(self, worker_id: str, job_type: str, job_size: int, public_payload: dict[str, Any], timeout_seconds: Optional[float] = None):
        body = {"worker_id": worker_id, "job_type": job_type, "job_size": job_size, "public_payload": public_payload}
        if timeout_seconds is not None:
            body["timeout_seconds"] = timeout_seconds
        return self.client.post("/jobs/create", json=self.sign_envelope("job_create", body))

    def read_job(self, job_id: str) -> dict[str, Any]:
        """What the network shows about a job: a solver gets story text only."""
        r = self.client.get("/jobs")
        r.raise_for_status()
        return next(j for j in r.json() if j["job_id"] == job_id)

    def submit_job(self, job_id: str, result: dict[str, Any]):
        return self.client.post(f"/jobs/{job_id}/submit", json=self.sign_envelope("job_submit", result))

    def settle_job(self, author_job_id: str, solver1_job_id: Optional[str] = None, solver2_job_id: Optional[str] = None):
        body: dict[str, Any] = {}
        if solver1_job_id is not None:
            body["solver1_job_id"] = solver1_job_id
        if solver2_job_id is not None:
            body["solver2_job_id"] = solver2_job_id
        return self.client.post(f"/jobs/{author_job_id}/settle", json=self.sign_envelope("job_settle", body))

    def submit_review(self, job_id: str, rating: int, comment: str = ""):
        return self.client.post("/reviews", json=self.sign_envelope("review", {"job_id": job_id, "rating": rating, "comment": comment}))
