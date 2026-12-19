"""Optional, single-worker terminal receipts. The host retains answers and ACL bindings.

Use a private directory, a stable secret (independent of user tokens) and one local
writer per application. No prompt, answer, bearer, role or callback is serialized.
The versioned MAC binds the current principal, exact event ordering and expiry.
"""
import hmac
import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import Any, Literal, Protocol

from .auth import Subject
from .feedback import to_activity

Terminal = Literal["completed", "failed", "cancelled"]
Stage = str | dict[str, str | int]
_STAGES = ("planning", "dispatch", "tool", "knowledge", "generating", "checking")


def project_stage(stage: Stage, sequence: int, *, activity: bool) -> tuple[str, dict[str, Any]]:
    """Validate raw receipts identically on emission, storage and replay."""
    if type(stage) is str and stage in _STAGES:
        return "progress", {"stage": stage}
    if activity and type(stage) is dict and all(type(k) is str for k in stage):
        report = to_activity(stage, sequence)
        if report is not None:
            return "activity", report
    raise ValueError("Invalid stage")


def _encode(stages: tuple[Stage, ...]) -> str:
    if type(stages) is not tuple or len(stages) > 256:
        raise ValueError("Invalid stage sequence")
    for sequence, stage in enumerate(stages, 1):
        project_stage(stage, sequence, activity=True)
    return json.dumps(stages, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True, slots=True)
class Receipt:
    status: Terminal
    stages: tuple[Stage, ...]
    answer_mac: bytes
    expires: float

    def expired(self) -> bool:
        return time() >= self.expires


class Journal(Protocol):
    """Trusted, bounded metadata adapter. Final writes must be atomic and short."""

    def save(self, owner: Subject, run_id: str, status: Terminal, stages: tuple[Stage, ...],
             answer: str | None, capacity: int, retention: float) -> None: ...

    def load(self, owner: Subject, run_id: str, retention: float) -> Receipt | None: ...

    def matches(self, receipt: Receipt, answer: str) -> bool: ...


class SQLiteJournal:
    """Reference adapter for a local ASGI worker. Expired rows are purged on access."""

    def __init__(self, path: Path | str, *, key: bytes):
        self._path = Path(path)
        if not self._path.is_absolute() or type(key) is not bytes or len(key) < 32:
            raise ValueError("Expected an absolute path and a private journal key")
        self._key = key
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS mra_receipts (
                application TEXT NOT NULL, run_id TEXT NOT NULL, issued REAL NOT NULL,
                expires REAL NOT NULL, status TEXT NOT NULL, stages TEXT NOT NULL,
                answer_mac BLOB NOT NULL, signature BLOB NOT NULL,
                PRIMARY KEY (application, run_id))""")
            db.execute("CREATE INDEX IF NOT EXISTS mra_expires ON mra_receipts(expires)")

    def _connect(self) -> sqlite3.Connection:
        # A busy data store must not stall the event loop waiting for another writer.
        return sqlite3.connect(self._path, timeout=0)

    def _answer_mac(self, answer: str) -> bytes:
        return hmac.digest(self._key, b"answer-v1\0" + answer.encode(), "sha256")

    def _sign(self, owner: Subject, run_id: str, issued: float, expires: float,
              status: str, stages: str, answer_mac: bytes) -> bytes:
        payload = [owner.application, owner.user_id, sorted(owner.roles), sorted(owner.projects),
                   sorted(owner.organizations), run_id, issued, expires, status, stages, answer_mac.hex()]
        data = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode()
        return hmac.digest(self._key, b"events-v1\0" + data, "sha256")

    def save(self, owner: Subject, run_id: str, status: Terminal, stages: tuple[Stage, ...],
             answer: str | None, capacity: int, retention: float) -> None:
        issued = float(time())
        expires = issued + retention
        steps = _encode(stages)
        digest = self._answer_mac(answer or "")
        signed = self._sign(owner, run_id, issued, expires, status, steps, digest)
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM mra_receipts WHERE expires <= ?", (issued,))
            db.execute("INSERT INTO mra_receipts VALUES(?,?,?,?,?,?,?,?)",
                       (owner.application, run_id, issued, expires, status, steps, digest, signed))
            db.execute("""DELETE FROM mra_receipts WHERE rowid IN (
                SELECT rowid FROM mra_receipts WHERE application = ?
                ORDER BY issued DESC, rowid DESC LIMIT -1 OFFSET ?)""", (owner.application, capacity))

    def load(self, owner: Subject, run_id: str, retention: float) -> Receipt | None:
        now = time()
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM mra_receipts WHERE expires <= ?", (now,))
            row = db.execute("""SELECT issued, expires, status, stages, answer_mac, signature
                                FROM mra_receipts WHERE application = ? AND run_id = ?""",
                             (owner.application, run_id)).fetchone()
        if row is None:
            return None
        issued, expires, status, steps, digest, signed = row
        if not hmac.compare_digest(signed, self._sign(owner, run_id, issued, expires, status, steps, digest)):
            return None
        end = min(expires, issued + retention)
        if not math.isfinite(end) or not issued <= now < end:
            return None
        try:
            decoded = json.loads(steps)
            if type(decoded) is not list or _encode(tuple(decoded)) != steps:
                return None
        except (TypeError, ValueError, RecursionError):
            return None
        return Receipt(status, tuple(decoded), digest, end)

    def matches(self, receipt: Receipt, answer: str) -> bool:
        return hmac.compare_digest(receipt.answer_mac, self._answer_mac(answer))
