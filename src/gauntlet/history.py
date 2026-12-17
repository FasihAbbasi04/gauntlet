"""Run history in SQLite, so every run can be compared with a saved baseline."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path(".gauntlet/history.sqlite")


@dataclass(frozen=True)
class RunRecord:
    id: int
    started_at: str
    description: str
    label: str
    is_baseline: bool
    summary: list[dict[str, Any]]


class HistoryStore:
    def __init__(self, path: str | Path = DEFAULT_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                label TEXT NOT NULL DEFAULT '',
                is_baseline INTEGER NOT NULL DEFAULT 0,
                data TEXT NOT NULL
            );
            """
        )
        self._db.commit()

    def save(self, data: dict[str, Any], label: str = "") -> int:
        cur = self._db.execute(
            "INSERT INTO runs (started_at, description, label, data) VALUES (?, ?, ?, ?)",
            (data["started_at"], data.get("description", ""), label, json.dumps(data)),
        )
        self._db.commit()
        assert cur.lastrowid is not None
        return cur.lastrowid

    def set_baseline(self, run_id: int) -> None:
        if self._db.execute("SELECT 1 FROM runs WHERE id = ?", (run_id,)).fetchone() is None:
            raise KeyError(f"no run with id {run_id}")
        with self._db:
            self._db.execute("UPDATE runs SET is_baseline = 0")
            self._db.execute("UPDATE runs SET is_baseline = 1 WHERE id = ?", (run_id,))

    def list(self, limit: int = 20) -> list[RunRecord]:
        rows = self._db.execute(
            "SELECT id, started_at, description, label, is_baseline, data FROM runs "
            "ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            RunRecord(r[0], r[1], r[2], r[3], bool(r[4]), json.loads(r[5])["summary"]) for r in rows
        ]

    def resolve(self, ref: str) -> dict[str, Any]:
        """Load a run by `latest`, `previous`, `baseline` or a numeric id."""
        queries: dict[str, tuple[str, tuple[object, ...]]] = {
            "latest": ("SELECT data FROM runs ORDER BY id DESC LIMIT 1", ()),
            "previous": ("SELECT data FROM runs ORDER BY id DESC LIMIT 1 OFFSET 1", ()),
            "baseline": ("SELECT data FROM runs WHERE is_baseline = 1", ()),
        }
        args: tuple[object, ...]
        if ref in queries:
            sql, args = queries[ref]
        elif ref.isdigit():
            sql, args = "SELECT data FROM runs WHERE id = ?", (int(ref),)
        else:
            raise KeyError(f"unknown run reference {ref!r}")
        row = self._db.execute(sql, args).fetchone()
        if row is None:
            raise KeyError(f"no run found for {ref!r}")
        data: dict[str, Any] = json.loads(row[0])
        return data

    def close(self) -> None:
        self._db.close()
