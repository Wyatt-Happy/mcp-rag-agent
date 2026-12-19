"""Optional single-writer crash receipts for a local ASGI instance.

Only an authenticated status and validated milestones survive a crash. Nothing
from this adapter can be used to execute a request or reconstruct an answer.
"""
from __future__ import annotations

import hmac
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from time import time

from .auth import Subject
from .journal import Receipt, SQLiteJournal, Stage, _encode


class DurableSQLiteJournal(SQLiteJournal):
    """Require ASGI lifespan. Use one database per app and a stable private key."""

    def __init__(self, path: Path | str, *, key: bytes):
        super().__init__(Path(path).resolve() if Path(path).is_absolute() else path, key=key)
        self._application: str | None = None
        self._capacity = 0
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS mra_inflight (
                application TEXT NOT NULL, run_id TEXT NOT NULL, stages TEXT NOT NULL,
                binding BLOB NOT NULL, issued REAL, expires REAL, signature BLOB NOT NULL,
                PRIMARY KEY(application, run_id))""")
            # The receipt insert and retirement must commit together, including cancellation.
            db.execute("""CREATE TRIGGER IF NOT EXISTS mra_finish_inflight
                AFTER INSERT ON mra_receipts BEGIN
                DELETE FROM mra_inflight WHERE application=NEW.application AND run_id=NEW.run_id;
                END""")

    def _seal(self, app: str, run_id: str, steps: str, binding: bytes,
              issued: float | None = None, expires: float | None = None) -> bytes:
        data = json.dumps([app, run_id, steps, binding.hex(), issued, expires],
                          allow_nan=False, separators=(",", ":")).encode()
        return hmac.digest(self._key, b"inflight-v1\0" + data, "sha256")

    def _binding(self, owner: Subject, run_id: str) -> bytes:
        # Reuse the existing canonical subject serialization, in a disjoint status domain.
        return self._sign(owner, run_id, 0.0, 0.0, "running", "[]", b"")

    @contextmanager
    def writer(self, application: str, capacity: int, retention: float) -> Iterator[None]:
        """SQLite releases the separate local writer lock even on process death."""
        lock = self._path.with_name(self._path.name + ".writer")
        with closing(sqlite3.connect(lock, timeout=0)) as lease:
            try:
                lease.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise RuntimeError("Durable journal writer unavailable") from None
            now = float(time())
            end = now + retention
            with closing(self._connect()) as db, db:
                db.execute("DELETE FROM mra_inflight WHERE expires <= ?", (now,))
                rows = db.execute("""SELECT run_id, stages, binding, signature FROM mra_inflight
                                     WHERE application=? AND issued IS NULL""", (application,)).fetchall()
                for run_id, steps, binding, signed in rows:
                    if not hmac.compare_digest(signed, self._seal(application, run_id, steps, binding)):
                        raise RuntimeError("Invalid in-flight receipt or journal key")
                    seal = self._seal(application, run_id, steps, binding, now, end)
                    db.execute("""UPDATE mra_inflight SET issued=?,expires=?,signature=?
                                  WHERE application=? AND run_id=?""", (now, end, seal, application, run_id))
                db.execute("""DELETE FROM mra_inflight WHERE rowid IN (
                    SELECT rowid FROM mra_inflight WHERE application=? AND issued IS NOT NULL
                    ORDER BY issued DESC, rowid DESC LIMIT -1 OFFSET ?)""", (application, capacity))
            self._application, self._capacity = application, capacity
            try:
                yield
            finally:
                self._application = None

    def begin(self, owner: Subject, run_id: str) -> None:
        if owner.application != self._application:
            raise RuntimeError("Missing journal lifespan")
        app = owner.application
        binding = self._binding(owner, run_id)
        seal = self._seal(app, run_id, "[]", binding)
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM mra_inflight WHERE expires <= ?", (time(),))
            count = db.execute("SELECT count(*) FROM mra_inflight WHERE application=? AND issued IS NULL",
                               (app,)).fetchone()[0]
            if count >= self._capacity:
                raise RuntimeError("Pending receipt capacity exhausted")
            db.execute("INSERT INTO mra_inflight VALUES(?,?,?,?,NULL,NULL,?)", (app, run_id, "[]", binding, seal))

    def checkpoint(self, owner: Subject, run_id: str, stages: tuple[Stage, ...]) -> None:
        if owner.application != self._application:
            raise RuntimeError("Missing journal lifespan")
        steps = _encode(stages)
        binding = self._binding(owner, run_id)
        seal = self._seal(owner.application, run_id, steps, binding)
        with closing(self._connect()) as db, db:
            change = db.execute("""UPDATE mra_inflight SET stages=?,signature=?
                        WHERE application=? AND run_id=? AND binding=? AND issued IS NULL""",
                                (steps, seal, owner.application, run_id, binding))
            if change.rowcount != 1:
                raise RuntimeError("Missing in-flight receipt")

    def load(self, owner: Subject, run_id: str, retention: float) -> Receipt | None:
        receipt = super().load(owner, run_id, retention)
        if receipt is not None or owner.application != self._application:
            return receipt
        now = time()
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM mra_inflight WHERE expires <= ?", (now,))
            row = db.execute("""SELECT stages,binding,issued,expires,signature FROM mra_inflight
                                WHERE application=? AND run_id=? AND issued IS NOT NULL""",
                             (owner.application, run_id)).fetchone()
        if not row:
            return None
        steps, binding, issued, expires, signed = row
        if not hmac.compare_digest(binding, self._binding(owner, run_id)):
            return None
        if not hmac.compare_digest(signed, self._seal(owner.application, run_id, steps, binding, issued, expires)):
            return None
        end = min(expires, issued + retention)
        if not issued <= now < end:
            return None
        stages = tuple(json.loads(steps))
        if _encode(stages) != steps:
            return None
        return Receipt("failed", stages, self._answer_mac(""), end)
