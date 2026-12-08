"""Opt-in, local revision registry for playbook evaluation and promotion.

The registry does not execute scripts, replace playbook files, or modify active
runs. Callers pin an active revision before dispatch and own evaluator trust.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path


class RevisionRegistry:
    """SQLite-backed immutable revisions and explicit compare-and-swap promotion."""

    def __init__(self, path: Path) -> None:
        self.path = path
        with closing(self._connect()) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS revision (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, parent TEXT,
                    script TEXT NOT NULL, dependencies TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS evaluation (
                    id TEXT PRIMARY KEY REFERENCES revision(id),
                    baseline TEXT NOT NULL REFERENCES revision(id),
                    evidence TEXT NOT NULL, passed INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS active (
                    name TEXT PRIMARY KEY, id TEXT NOT NULL REFERENCES revision(id)
                );
                CREATE TABLE IF NOT EXISTS promotion (
                    seq INTEGER PRIMARY KEY, name TEXT NOT NULL,
                    previous TEXT, current TEXT NOT NULL
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    @staticmethod
    def _active(db: sqlite3.Connection, name: str) -> str | None:
        row = db.execute("SELECT id FROM active WHERE name = ?", (name,)).fetchone()
        return row[0] if row else None

    def register(
        self, name: str, script: str, parent: str | None = None,
        dependencies: dict[str, str] | None = None,
    ) -> str:
        """Store immutable content and lineage; identical inputs deduplicate."""
        if not name.strip() or not script.strip():
            raise ValueError("name and script must not be empty")
        deps = json.dumps(dependencies or {}, sort_keys=True, separators=(",", ":"))
        identity = json.dumps([name, parent, script, deps], ensure_ascii=False)
        revision = hashlib.sha256(identity.encode()).hexdigest()
        with closing(self._connect()) as db, db:
            if parent is not None:
                row = db.execute("SELECT name FROM revision WHERE id = ?", (parent,)).fetchone()
                if row is None or row[0] != name:
                    raise ValueError("parent must belong to the same playbook")
            db.execute(
                "INSERT OR IGNORE INTO revision(id,name,parent,script,dependencies) "
                "VALUES (?,?,?,?,?)", (revision, name, parent, script, deps)
            )
        return revision

    def bootstrap(self, name: str, revision: str, *, approved: bool) -> None:
        """Explicitly trust the first baseline; never replace an existing one."""
        if not approved:
            raise ValueError("explicit approval required")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT parent FROM revision WHERE id = ? AND name = ?", (revision, name)
            ).fetchone()
            if row is None or row[0] is not None or self._active(db, name) is not None:
                raise ValueError("bootstrap requires an uninitialized root revision")
            db.execute("INSERT INTO active VALUES (?,?)", (name, revision))
            db.execute(
                "INSERT INTO promotion(name,previous,current) VALUES (?,NULL,?)",
                (name, revision),
            )

    def evaluate(
        self, revision: str, baseline: str, *, case_ids: list[str],
        baseline_quality: float, candidate_quality: float,
        baseline_cost: float, candidate_cost: float,
    ) -> bool:
        """Persist one immutable externally measured comparison; reject regressions."""
        values = (baseline_quality, candidate_quality, baseline_cost, candidate_cost)
        if (
            not case_ids or len(set(case_ids)) != len(case_ids)
            or any(not case.strip() for case in case_ids)
            or not all(math.isfinite(v) and v >= 0 for v in values)
            or max(baseline_quality, candidate_quality) > 1
        ):
            raise ValueError("invalid evaluation evidence")
        passed = candidate_quality >= baseline_quality and candidate_cost <= baseline_cost
        evidence = json.dumps([case_ids, *values], allow_nan=False)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT name,parent FROM revision WHERE id = ?", (revision,)
            ).fetchone()
            if row is None or row[1] != baseline or self._active(db, row[0]) != baseline:
                raise ValueError("candidate must descend from the current baseline")
            db.execute(
                "INSERT INTO evaluation VALUES (?,?,?,?)",
                (revision, baseline, evidence, int(passed)),
            )
        return passed

    def pin(self, name: str) -> tuple[str, str]:
        """Return exact revision ID and script for a caller-owned execution."""
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT r.id,r.script FROM active a JOIN revision r ON a.id=r.id "
                "WHERE a.name=?", (name,)
            ).fetchone()
        if row is None:
            raise KeyError(name)
        return row[0], row[1]

    def promote(
        self, name: str, revision: str, *, expected: str,
        approved: bool, rollback: bool = False,
    ) -> None:
        """Promote a passing candidate or explicitly restore a historical revision."""
        if not approved or revision == expected:
            raise ValueError("explicit approval and a different revision required")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._active(db, name) != expected:
                raise ValueError("active revision changed")
            if rollback:
                row = db.execute(
                    "SELECT 1 FROM promotion WHERE name=? AND current=?",
                    (name, revision),
                ).fetchone()
            else:
                row = db.execute(
                    "SELECT 1 FROM evaluation e JOIN revision r ON e.id=r.id "
                    "WHERE r.name=? AND e.id=? AND e.baseline=? AND e.passed=1",
                    (name, revision, expected),
                ).fetchone()
            if row is None:
                raise ValueError("revision is not eligible for promotion")
            db.execute("UPDATE active SET id=? WHERE name=?", (revision, name))
            db.execute(
                "INSERT INTO promotion(name,previous,current) VALUES (?,?,?)",
                (name, expected, revision),
            )
