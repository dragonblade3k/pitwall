"""Spend cut off for the public demo.

Cloud Billing sends budget updates to a Pub/Sub topic; a push subscription delivers them here (authenticated,
not public). Two steps, nothing deleted:

1. Cost reaches the budget: set ops/status.showcase in Firestore. The web app then sends every visitor to the
   free static showcase (demo video and screenshots on GitHub Pages) and runs nothing, so no LLM, OpenF1 or
   agent work happens. Undo: delete the ops/status document (or set showcase to false).
2. Cost reaches twice the budget (something is still spending): switch the public web service to internal only
   ingress, taking it offline. Undo: `gcloud run services update pitwall-strategist --ingress all`.
"""
from __future__ import annotations

import base64
import json
import os

import httpx
from fastapi import FastAPI, Request

PROJECT = os.environ.get("GCP_PROJECT", "")
REGION = os.environ.get("GCP_REGION", "us-west1")
SERVICES = [s for s in os.environ.get("CUTOFF_SERVICES", "pitwall-strategist").split(",") if s]
META = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"

app = FastAPI()


def decide(update: dict) -> int:
    """0 = fine, 1 = showcase only (cost reached the budget), 2 = take the site offline (twice the budget)."""
    try:
        cost, budget = float(update.get("costAmount", 0)), float(update.get("budgetAmount", 1e12))
    except (TypeError, ValueError):
        return 0
    return 2 if cost >= 2 * budget else 1 if cost >= budget else 0


async def _token(c: httpx.AsyncClient) -> str:
    r = await c.get(META, headers={"Metadata-Flavor": "Google"})
    r.raise_for_status()
    return r.json()["access_token"]


async def cut_off(c: httpx.AsyncClient) -> list[dict]:
    tok = await _token(c)
    out = []
    for s in SERVICES:
        url = (f"https://run.googleapis.com/v2/projects/{PROJECT}/locations/{REGION}/services/{s}"
               "?update_mask=ingress")
        r = await c.patch(url, headers={"Authorization": f"Bearer {tok}"},
                          json={"ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY"})
        out.append({"service": s, "status": r.status_code})
    return out


@app.post("/")
async def budget_push(request: Request):
    body = await request.json()
    msg = body.get("message") or {}
    try:
        update = json.loads(base64.b64decode(msg.get("data", "")).decode() or "{}")
    except Exception:  # noqa: BLE001 - malformed message: acknowledge and ignore
        update = {}
    dry = bool(update.get("dryRun"))
    level = decide(update)
    result = {"kind": "budget_update", "cost": update.get("costAmount"), "budget": update.get("budgetAmount"),
              "level": level, "dry_run": dry}
    if level >= 1 and not dry:
        from ..common.store import now, store
        store().set("ops", "status", {"showcase": True, "reason": f"cost {update.get('costAmount')} of "
                                      f"{update.get('budgetAmount')}", "updated_at": now()}, merge=True)
    if level >= 2 and not dry:
        async with httpx.AsyncClient(timeout=30) as c:
            result["services"] = await cut_off(c)
    print(json.dumps(result), flush=True)
    return result   # 2xx acknowledges the message
