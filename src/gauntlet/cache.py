"""On-disk response cache so repeated runs are free and reproducible."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from gauntlet.providers import Completion


def cache_key(
    model: str,
    messages: list[dict[str, str]],
    temperature: float,
    max_tokens: int,
    provider: str = "openrouter",
) -> str:
    payload = json.dumps(
        {"p": provider, "m": model, "msg": messages, "t": temperature, "mx": max_tokens},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ResponseCache:
    """SQLite cache of responses. A `seed` cache is read on a miss, and hits are copied in,
    so a small cache for CI can be filled from a larger local one without new calls."""

    def __init__(self, path: str | Path, seed: ResponseCache | None = None) -> None:
        self.seed = seed
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.execute("CREATE TABLE IF NOT EXISTS responses (key TEXT PRIMARY KEY, value TEXT)")
        self._db.commit()

    def get(self, key: str) -> Completion | None:
        row = self._db.execute("SELECT value FROM responses WHERE key = ?", (key,)).fetchone()
        if row is None:
            hit = self.seed.get(key) if self.seed else None
            if hit is not None:
                self.put(key, hit)
            return hit
        return Completion(**json.loads(row[0]))

    def put(self, key: str, value: Completion) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO responses (key, value) VALUES (?, ?)",
            (key, json.dumps(asdict(value))),
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()
