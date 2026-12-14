"""Drive the Pit Wall API end to end: list races, start a run, poll, print the outcome."""
import json, sys, time
import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8100"
circuit = sys.argv[2] if len(sys.argv) > 2 else "Sakhir"
driver = int(sys.argv[3]) if len(sys.argv) > 3 else 44
lap = int(sys.argv[4]) if len(sys.argv) > 4 else 12
import os
c = httpx.Client(base_url=BASE, timeout=120)
if os.environ.get("PITWALL_PASSWORD"):
    print("login", c.post("/api/login", json={"password": os.environ["PITWALL_PASSWORD"]}).status_code)
races = c.get("/api/races", params={"year": 2024}).json()["races"]
race = next(r for r in races if r["circuit"] == circuit)
print("race", race)
run = c.post("/api/runs", json={"session_key": race["session_key"], "driver": driver, "lap": lap, "question": ""}).json()
rid = run["run_id"]; print("run", rid)
for _ in range(120):
    r = c.get(f"/api/runs/{rid}").json()
    if r["status"] not in ("queued", "running"):
        break
    time.sleep(2)
print("status", r["status"], r.get("error", ""))
for e in r.get("trace", []):
    print(f"+{e['t']:>6}s {e['agent']:<10} {e['event']:<26} {json.dumps(e['detail'])[:220]}")
res = r.get("result")
if res:
    print("PLAN", res["plan"]["stops"], res["plan"]["source"], "self_corrected", res["self_corrected"])
    print("BEST", res["best_found"][:2])
    print("BRIEF", res["brief"])
    print("USAGE", res["usage"], res["elapsed_s"], "s")
