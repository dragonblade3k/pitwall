"""Durable state: Firestore in the cloud, a JSON file locally.

Collections
  runs/{run_id}          one strategy run: request, trace, plan iterations, brief, approval
  profiles/{user}        long-term user memory: favourite driver, style, notes
  calibration/{circuit}  learned corrections from debriefs (deg multiplier, pit loss)
  predictions/{id}       every published call, graded later against the real race
  ratelimit/{user_hour}  run counter for the rate limiter

Cloud Run instances are disposable, so nothing here lives in process memory;
the in-process dict in LocalStore is only used for tests and offline runs.
"""
from __future__ import annotations

import json
import os
import threading
import time
from typing import Any

from . import config


class LocalStore:
    def __init__(self, path: str):
        self.path = os.path.abspath(path)
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)

    def _load(self) -> dict:
        if not os.path.exists(self.path):
            return {}
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)

    def _save(self, data: dict) -> None:
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, default=str)
        os.replace(tmp, self.path)

    def get(self, coll: str, doc: str) -> dict | None:
        with self._lock:
            return self._load().get(coll, {}).get(doc)

    def set(self, coll: str, doc: str, value: dict, merge: bool = False) -> None:
        with self._lock:
            data = self._load()
            c = data.setdefault(coll, {})
            c[doc] = {**c.get(doc, {}), **value} if merge else value
            self._save(data)

    def list(self, coll: str, limit: int = 50) -> list[dict]:
        with self._lock:
            items = list(self._load().get(coll, {}).items())
        items.sort(key=lambda kv: kv[1].get("updated_at", 0), reverse=True)
        return [{"id": k, **v} for k, v in items[:limit]]

    def incr(self, coll: str, doc: str, field: str = "n") -> int:
        with self._lock:
            data = self._load()
            c = data.setdefault(coll, {})
            d = c.setdefault(doc, {field: 0})
            d[field] = d.get(field, 0) + 1
            self._save(data)
            return d[field]


class FirestoreStore:
    def __init__(self):
        from google.cloud import firestore  # imported lazily: not needed locally
        self._fs = firestore
        self.db = firestore.Client(project=config.GCP_PROJECT or None)

    def get(self, coll, doc):
        snap = self.db.collection(coll).document(doc).get()
        return snap.to_dict() if snap.exists else None

    def set(self, coll, doc, value, merge=False):
        self.db.collection(coll).document(doc).set(value, merge=merge)

    def list(self, coll, limit=50):
        q = (self.db.collection(coll).order_by("updated_at", direction=self._fs.Query.DESCENDING)
             .limit(limit))
        return [{"id": s.id, **s.to_dict()} for s in q.stream()]

    def incr(self, coll, doc, field="n"):
        ref = self.db.collection(coll).document(doc)
        ref.set({field: self._fs.Increment(1)}, merge=True)
        return int(ref.get().to_dict().get(field, 0))


_store = None


def store():
    global _store
    if _store is None:
        _store = FirestoreStore() if config.STORE_BACKEND == "firestore" else LocalStore(config.LOCAL_STORE_PATH)
    return _store


def now() -> float:
    return time.time()


def rate_limit(user: str) -> int:
    """Count a run against the user's hourly budget; raise when over it."""
    from .guards import GuardrailViolation
    bucket = f"{user}_{int(time.time() // 3600)}"
    n = store().incr("ratelimit", bucket)
    if n > config.MAX_RUNS_PER_HOUR:
        raise GuardrailViolation("rate_limit", f"{n - 1} runs this hour; limit is {config.MAX_RUNS_PER_HOUR}")
    return n


def guest_limit(user: str) -> int:
    """Public demo budget: a guest's hourly cap, then the shared daily cap across every guest."""
    from .guards import GuardrailViolation
    hour = store().incr("ratelimit", f"{user}_{int(time.time() // 3600)}")
    if hour > config.GUEST_RUNS_PER_HOUR:
        raise GuardrailViolation("guest_hour_limit", f"demo limit: {config.GUEST_RUNS_PER_HOUR} AI calls per hour")
    day = store().incr("ratelimit", f"guests_day_{time.strftime('%Y%m%d', time.gmtime())}")
    if day > config.GUEST_RUNS_PER_DAY:
        raise GuardrailViolation("guest_day_limit", f"the demo's {config.GUEST_RUNS_PER_DAY} AI calls for today are used up")
    return day


def expires_at(days: int) -> Any:
    """Expiry stamp for guest data (a Firestore TTL policy deletes it); a plain string in the local JSON store."""
    import datetime as _dt
    t = _dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=days)
    return t if config.STORE_BACKEND == "firestore" else t.isoformat()


def jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))
