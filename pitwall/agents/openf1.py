"""OpenF1 client: GET only, host allowlisted, responses cached on disk.

Historical race data never changes, so the cache makes runs reproducible and
keeps us well under OpenF1's free-tier rate limit.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from urllib.parse import urlencode

import httpx

from ..common import config
from ..common.guards import check_url

ALLOWED_ENDPOINTS = {"sessions", "laps", "stints", "pit", "race_control", "weather", "drivers", "position", "intervals"}
_lock = asyncio.Lock()
_last_call = 0.0


def _cache_path(url: str) -> str:
    os.makedirs(config.CACHE_DIR, exist_ok=True)
    return os.path.join(config.CACHE_DIR, hashlib.sha256(url.encode()).hexdigest()[:24] + ".json")


async def get(endpoint: str, **params) -> list[dict]:
    if endpoint not in ALLOWED_ENDPOINTS:
        raise ValueError(f"endpoint {endpoint!r} not allowed")
    url = check_url(f"{config.OPENF1_BASE}/{endpoint}?{urlencode(params)}", "telemetry")
    path = _cache_path(url)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    global _last_call
    async with _lock:  # serialize live calls, at most ~3 per second
        wait = 0.35 - (time.time() - _last_call)
        if wait > 0:
            await asyncio.sleep(wait)
        for attempt in range(4):
            async with httpx.AsyncClient(timeout=40) as c:
                r = await c.get(url)
            _last_call = time.time()
            if r.status_code == 429:
                await asyncio.sleep(2 + attempt * 2)
                continue
            r.raise_for_status()
            data = r.json()
            break
        else:
            raise RuntimeError("OpenF1 rate limited")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data
