"""SHA-256 hash-chained append-only audit ledger."""

import hashlib
import threading
import time
from typing import Any, Optional

from creditline.identity import canonical_json

GENESIS_HASH = "0" * 64


def _entry_hash(entry: dict[str, Any]) -> str:
    body = {k: entry[k] for k in ("index", "timestamp", "event_type", "actor", "details", "prev_hash")}
    return hashlib.sha256(canonical_json(body)).hexdigest()


class AuditLedger:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.entries: list[dict[str, Any]] = []

    def clear(self) -> None:
        with self._lock:
            self.entries.clear()

    def append(self, event_type: str, actor: str, details: dict[str, Any], timestamp: Optional[float] = None) -> dict[str, Any]:
        ts = time.time() if timestamp is None else timestamp
        with self._lock:
            prev = self.entries[-1]["entry_hash"] if self.entries else GENESIS_HASH
            entry = {
                "index": len(self.entries),
                "timestamp": ts,
                "event_type": event_type,
                "actor": actor,
                "details": details,
                "prev_hash": prev,
            }
            entry["entry_hash"] = _entry_hash(entry)
            self.entries.append(entry)
            return dict(entry)

    def all_entries(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(e) for e in self.entries]

    def verify_chain(self) -> tuple[bool, Optional[int]]:
        with self._lock:
            prev = GENESIS_HASH
            for idx, entry in enumerate(self.entries):
                if entry.get("index") != idx or entry.get("prev_hash") != prev:
                    return False, idx
                if entry.get("entry_hash") != _entry_hash(entry):
                    return False, idx
                prev = entry["entry_hash"]
            return True, None
