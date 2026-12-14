"""Custom evaluation harness: strategy calls against what really happened.

Task set: 2024 dry races x drivers. For each case the decision lap is 30% of race
distance, and the case is kept only if the driver had not yet made the stop being
predicted (first stint still running at least 3 laps after the decision lap).
Nothing after the decision lap is visible to the agent (telemetry clips the future).

Every case runs end to end through the deployed system: web API -> strategist ->
A2A telemetry and rules agents -> verifier loop. Ground truth comes from the
telemetry agent's actual_outcome skill (OpenF1 stints).

Metrics per case
  pit_err_final     |predicted next pit lap - actual|, final (verified) plan
  pit_err_first     same for the planner's first proposal (no self-correction)
  pit_err_search    same for the simulator's best plan alone (no LLM)
  hit3_*            error within 3 laps
  compound_ok       predicted next compound == actual next compound
  first_valid       first proposal passed the verifier (rules and tyre life)
  self_corrected    the verifier rejected at least one plan before acceptance
  latency_s, llm_calls, tokens, rag_rounds, citations

Usage
  python -m evals.harness --base http://127.0.0.1:8100 --repeats 2 --out evals/results
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics as st
import time

import httpx

from pitwall.common import config
from pitwall.common.a2a_util import call_agent

RACES = ["Sakhir", "Jeddah", "Suzuka", "Shanghai", "Miami", "Catalunya", "Hungaroring",
         "Zandvoort", "Monza", "Baku", "Austin", "Yas Marina Circuit"]
DRIVERS = [1, 16, 4]          # Verstappen, Leclerc, Norris
DECISION_FRACTION = 0.30


async def build_cases(api: httpx.AsyncClient) -> list[dict]:
    races = (await api.get("/api/races", params={"year": 2024})).json()["races"]
    cases = []
    for name in RACES:
        race = next((r for r in races if r["circuit"] == name), None)
        if not race:
            continue
        info = {}
        for attempt in range(4):          # OpenF1 can rate limit or a cold start can time out
            r = await api.get("/api/drivers", params={"session_key": race["session_key"]})
            info = r.json() if r.status_code == 200 else {}
            if "total_laps" in info:
                break
            await asyncio.sleep(5 * (attempt + 1))
        if "total_laps" not in info:
            print(f"skip {name}: drivers lookup failed", flush=True)
            continue
        lap = max(5, round(info["total_laps"] * DECISION_FRACTION))
        for d in DRIVERS:
            out = await call_agent(config.TELEMETRY_URL, "actual_outcome",
                                   {"session_key": race["session_key"], "driver": d, "lap": lap})
            if not out.get("ok") or not out.get("next_pit_lap") or out["next_pit_lap"] < lap + 3:
                continue
            cases.append({"circuit": name, "session_key": race["session_key"], "driver": d, "lap": lap,
                          "total_laps": info["total_laps"], "actual_pit": out["next_pit_lap"],
                          "actual_compound": out["next_compound"], "actual_stops_after": out["stops_after_lap"]})
    return cases


def _first_stop(stops):
    return (stops[0]["pit_lap"], stops[0]["compound"]) if stops else (None, None)


async def run_case(api: httpx.AsyncClient, case: dict) -> dict:
    t0 = time.time()
    rid = (await api.post("/api/runs", json={"session_key": case["session_key"], "driver": case["driver"],
                                             "lap": case["lap"], "question": ""})).json()["run_id"]
    for _ in range(150):
        r = (await api.get(f"/api/runs/{rid}")).json()
        if r["status"] not in ("queued", "running"):
            break
        await asyncio.sleep(2)
    row = {**case, "run_id": rid, "status": r["status"], "latency_s": round(time.time() - t0, 1)}
    res = r.get("result")
    if not res:
        row["error"] = r.get("error")
        return row
    its = res["iterations"]
    fp, fc = _first_stop(res["plan"]["stops"])
    p1, c1 = _first_stop(its[0]["plan"]["stops"]) if its else (None, None)
    sp, sc = _first_stop(res["best_found"][0]["stops"])
    a = case["actual_pit"]
    err = lambda p: None if p is None else abs(p - a)
    row.update({
        "pred_pit_final": fp, "pred_compound_final": fc, "pit_err_final": err(fp),
        "pred_pit_first": p1, "pit_err_first": err(p1), "first_valid": bool(its and not its[0]["issues"]),
        "pred_pit_search": sp, "pit_err_search": err(sp),
        "compound_ok": fc == case["actual_compound"],
        "stops_pred": len(res["plan"]["stops"]), "stops_ok": len(res["plan"]["stops"]) == case["actual_stops_after"],
        "self_corrected": res["self_corrected"], "iterations": len(its), "plan_source": res["plan"]["source"],
        "llm_calls": res["usage"]["calls"], "tokens": res["usage"]["prompt_tokens"] + res["usage"]["completion_tokens"],
        "prompt_tokens": res["usage"]["prompt_tokens"], "completion_tokens": res["usage"]["completion_tokens"],
        "rag_rounds": len(res["rules"]["rounds"]), "citations": len(res["rules"]["citations"]),
        "world_mismatch": any(e["event"] == "world_mismatch" for e in r.get("trace", [])),
        "agent_elapsed_s": res["elapsed_s"]})
    return row


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if r.get("pit_err_final") is not None]
    def m(key):
        v = [r[key] for r in ok if r.get(key) is not None]
        return round(st.fmean(v), 2) if v else None
    def rate(key):
        return round(sum(1 for r in ok if r.get(key)) / len(ok), 3) if ok else None
    def hit(key, k=3):
        v = [r[key] for r in ok if r.get(key) is not None]
        return round(sum(1 for x in v if x <= k) / len(v), 3) if v else None
    lat = sorted(r["latency_s"] for r in ok)
    return {
        "cases_run": len(rows), "cases_completed": len(ok),
        "completion_rate": round(len(ok) / len(rows), 3) if rows else None,
        "pit_mae_final": m("pit_err_final"), "pit_mae_first_proposal": m("pit_err_first"), "pit_mae_search_only": m("pit_err_search"),
        "hit3_final": hit("pit_err_final"), "hit3_first_proposal": hit("pit_err_first"), "hit3_search_only": hit("pit_err_search"),
        "first_proposal_valid_rate": rate("first_valid"), "final_valid_rate": 1.0 if ok else None,
        "self_correction_rate": rate("self_corrected"), "world_mismatch_rate": rate("world_mismatch"),
        "next_compound_accuracy": rate("compound_ok"), "remaining_stops_accuracy": rate("stops_ok"),
        "latency_p50_s": lat[len(lat) // 2] if lat else None,
        "latency_p90_s": lat[min(len(lat) - 1, int(len(lat) * 0.9))] if lat else None,
        "llm_calls_mean": m("llm_calls"), "tokens_mean": m("tokens"),
        "prompt_tokens_mean": m("prompt_tokens"), "completion_tokens_mean": m("completion_tokens"),
        "rag_rounds_mean": m("rag_rounds"), "citations_mean": m("citations"),
    }


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8100")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default="evals/results")
    ap.add_argument("--cookie", default=os.environ.get("PITWALL_COOKIE", ""))
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    cookies = {"pitwall_session": a.cookie} if a.cookie else {}
    async with httpx.AsyncClient(base_url=a.base, timeout=180, cookies=cookies) as api:
        if os.environ.get("PITWALL_PASSWORD"):
            (await api.post("/api/login", json={"password": os.environ["PITWALL_PASSWORD"], "user": "evaluator"})).raise_for_status()
        cases = await build_cases(api)
        if a.limit:
            cases = cases[:a.limit]
        print(f"{len(cases)} cases", flush=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        all_rows, per_repeat = [], []
        for rep in range(1, a.repeats + 1):
            rows = []
            for i, c in enumerate(cases, 1):
                row = await run_case(api, c)
                row["repeat"] = rep
                rows.append(row)
                print(f"[{rep}.{i}/{len(cases)}] {c['circuit']} #{c['driver']} L{c['lap']}: actual L{c['actual_pit']} "
                      f"{c['actual_compound']} | final {row.get('pred_pit_final')} {row.get('pred_compound_final')} "
                      f"| first {row.get('pred_pit_first')} | search {row.get('pred_pit_search')} | "
                      f"corr {row.get('self_corrected')} | {row['latency_s']}s {row.get('error') or ''}", flush=True)
            all_rows += rows
            per_repeat.append(summarize(rows))
        overall = summarize(all_rows)
        def spread(key):
            v = [s[key] for s in per_repeat if s.get(key) is not None]
            return {"mean": round(st.fmean(v), 3), "stdev": round(st.pstdev(v), 3)} if v else None
        report = {"date": time.strftime("%Y-%m-%d %H:%M %Z"), "base": a.base, "repeats": a.repeats,
                  "cases_per_repeat": len(cases), "overall": overall, "per_repeat": per_repeat,
                  "variance_across_repeats": {k: spread(k) for k in ("pit_mae_final", "pit_mae_first_proposal",
                                              "hit3_final", "self_correction_rate", "first_proposal_valid_rate",
                                              "next_compound_accuracy", "latency_p50_s", "tokens_mean")}}
        with open(os.path.join(a.out, f"eval_{stamp}.json"), "w") as f:
            json.dump({"report": report, "rows": all_rows}, f, indent=1)
        print(json.dumps(report, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
