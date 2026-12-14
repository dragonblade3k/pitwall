"""Pit Wall web app: the strategist service, its human approval surface and its API.

Auth: a password (UI_PASSWORD) exchanged for a signed session cookie.
Every state change goes through pydantic validation and the guardrails module.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import secrets
import os
import re
import time

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator

from ..agents import publisher, strategist
from ..common import config, guards
from ..common.a2a_util import call_agent
from ..common.store import expires_at, guest_limit, now, rate_limit, store

app = FastAPI(title="Pit Wall", docs_url=None, redoc_url=None)
HERE = os.path.dirname(__file__)
COOKIE = "pitwall_session"


def _sign(user: str) -> str:
    sig = hmac.new(config.APPROVAL_SECRET.encode(), f"session:{user}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{user}.{sig}"


def _user(request: Request) -> str:
    if not config.UI_PASSWORD:
        if config.STORE_BACKEND == "firestore":  # deployed without a password: fail closed
            raise HTTPException(503, "UI password not configured")
        return "default"  # local development only
    raw = request.cookies.get(COOKIE, "")
    user, _, _ = raw.partition(".")
    if user and hmac.compare_digest(raw, _sign(user)):
        return user
    raise HTTPException(401, "login required")


class Login(BaseModel):
    password: str = Field(max_length=200)
    user: str = Field(default="shantanu", pattern=r"^[a-z0-9_]{2,24}$")
    team: str | None = Field(default=None, max_length=40)


def team_slug(team: str) -> str:
    return "team_" + re.sub(r"[^a-z0-9]+", "_", team.lower()).strip("_")[:30]


GUEST_SEP = "~g"


def is_guest(user: str) -> bool:
    """Public demo sessions: team_<slug>~g<random>. Each guest is its own sandbox, walled off like a team."""
    return GUEST_SEP in str(user)


def _ttl(user: str) -> dict:
    """Guest data carries an expiry; a Firestore TTL policy deletes it."""
    return {"expires_at": expires_at(config.GUEST_TTL_DAYS)} if is_guest(user) else {}


def team_of(user: str) -> str | None:
    """Display name of the team a session belongs to; None for race control (admin)."""
    if not str(user).startswith("team_"):
        return None
    base = str(user).split(GUEST_SEP)[0]
    return next((t for t in config.TEAM_PASSWORDS if team_slug(t) == base), None) or "?"


def _own(r: dict, user: str) -> None:
    """Permission scoping: a team can only see and act on its own calls."""
    if team_of(user) is not None and r.get("user") != user:
        raise guards.GuardrailViolation("team_scope", "that call belongs to another team")


async def _check_driver(user: str, session_key: int, driver: int) -> None:
    """Permission scoping: a team can only ask for calls for its own two cars in this race."""
    team = team_of(user)
    if team is None:
        return
    roster = await call_agent(config.TELEMETRY_URL, "drivers", {"session_key": session_key})
    mine = {d["number"] for d in roster.get("drivers", []) if d.get("team") == team}
    if int(driver) not in mine:
        raise guards.GuardrailViolation("team_scope", f"car {driver} is not a {team} car in this race")


class RunRequest(BaseModel):
    session_key: int = Field(ge=1000, le=99999)
    driver: int = Field(ge=1, le=99)
    lap: int = Field(ge=3, le=90)
    question: str = Field(default="", max_length=400)
    live: bool = False     # live replay: decide during this lap (see telemetry.race_state)

    @field_validator("question")
    @classmethod
    def _q(cls, v: str) -> str:
        return v.strip()


class Reject(BaseModel):
    reason: str = Field(default="", max_length=300)


class Profile(BaseModel):
    favorite_driver: int | None = Field(default=None, ge=1, le=99)
    team: str | None = Field(default=None, max_length=40, pattern=r"^[A-Za-z0-9 .&'-]*$")
    risk: str = Field(default="balanced", pattern="^(aggressive|balanced|conservative)$")


class Decision(BaseModel):
    now_lap: int | None = Field(default=None, ge=1, le=100)


class Note(BaseModel):
    title: str = Field(max_length=80)
    text: str = Field(max_length=1500)


@app.exception_handler(guards.GuardrailViolation)
async def _guard_handler(_req, exc: guards.GuardrailViolation):
    print({"kind": "guardrail_block", "guard": exc.guard, "detail": exc.detail}, flush=True)
    return JSONResponse({"blocked": True, "guard": exc.guard, "detail": exc.detail}, status_code=403)


_SHOW = {"at": 0.0, "on": False}


def showcase_on() -> bool:
    """Spend cut off: when the monthly budget is used up, the budget listener sets ops/status.showcase and the
    site sends visitors to the static showcase (video and screenshots) instead of running anything."""
    if time.time() - _SHOW["at"] > 60:
        try:
            _SHOW["on"] = bool((store().get("ops", "status") or {}).get("showcase"))
        except Exception:  # noqa: BLE001 - never break the site over the flag
            pass
        _SHOW["at"] = time.time()
    return _SHOW["on"]


@app.middleware("http")
async def _showcase_gate(request: Request, call_next):
    if showcase_on() and request.url.path not in ("/healthz", "/api/demo"):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "The live demo is resting; see the showcase.", "showcase": config.SHOWCASE_URL},
                                status_code=503)
        return RedirectResponse(config.SHOWCASE_URL, status_code=302)
    return await call_next(request)


@app.get("/")
async def index():
    return FileResponse(os.path.join(HERE, "index.html"))


@app.get("/healthz")
async def health():
    return {"ok": True, "role": "strategist", "store": config.STORE_BACKEND}


@app.get("/api/teams")
async def teams():
    """Public: which team accounts exist (names only)."""
    return {"teams": sorted(config.TEAM_PASSWORDS)}


@app.post("/api/login")
async def login(body: Login, response: Response):
    if body.team:
        pw = config.TEAM_PASSWORDS.get(body.team)
        ok = bool(pw) and hmac.compare_digest(body.password, pw)
        user = team_slug(body.team)
    else:   # race control (admin): the original single password
        ok = bool(config.UI_PASSWORD) and hmac.compare_digest(body.password, config.UI_PASSWORD)
        user = body.user
    if not ok:
        await asyncio.sleep(1.0)
        raise HTTPException(401, "wrong team or password")
    response.set_cookie(COOKIE, _sign(user), httponly=True, secure=True, samesite="strict", max_age=7 * 86400)
    return {"ok": True, "user": user, "team": team_of(user)}


class Guest(BaseModel):
    team: str = Field(max_length=40)


@app.post("/api/guest")
async def guest_login(body: Guest, response: Response):
    """Public demo: a throwaway pit wall for one team. No password; never publishes; data expires."""
    if not config.GUEST_MODE:
        raise HTTPException(404, "demo mode is off")
    if body.team not in config.TEAM_PASSWORDS:
        raise HTTPException(400, "unknown team")
    user = f"{team_slug(body.team)}{GUEST_SEP}{secrets.token_hex(4)}"
    response.set_cookie(COOKIE, _sign(user), httponly=True, secure=True, samesite="strict", max_age=86400)
    return {"ok": True, "user": user, "team": team_of(user), "guest": True}


@app.get("/api/demo")
async def demo_info():
    """Public: whether the guest demo is on and its limits."""
    return {"guest_mode": config.GUEST_MODE, "per_hour": config.GUEST_RUNS_PER_HOUR, "per_day": config.GUEST_RUNS_PER_DAY,
            "showcase": config.SHOWCASE_URL, "resting": showcase_on()}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/races")
async def races(request: Request, year: int = 2024):
    _user(request)
    if not 2023 <= year <= 2026:
        raise HTTPException(400, "year out of range")
    r = await call_agent(config.TELEMETRY_URL, "list_races", {"year": year})
    return r


@app.get("/api/drivers")
async def drivers(request: Request, session_key: int):
    _user(request)
    return await call_agent(config.TELEMETRY_URL, "drivers", {"session_key": session_key})


@app.post("/api/runs")
async def start_run(body: RunRequest, request: Request, bg: BackgroundTasks):
    user = _user(request)
    q = guards.validate_question(body.question)      # raises GuardrailViolation -> 403
    await _check_driver(user, body.session_key, body.driver)
    guest_limit(user) if is_guest(user) else rate_limit(user)
    run_id = strategist.new_run_id()
    req = {**body.model_dump(), "question": q}

    async def _go():
        try:
            await strategist.run_strategy(run_id, req, user)
        except Exception as e:  # noqa: BLE001 - recorded in the run document
            print({"kind": "run_failed", "run": run_id, "error": str(e)}, flush=True)

    store().set("runs", run_id, {"request": req, "user": user, "status": "queued", "created_at": now(),
                                 "updated_at": now(), "trace": [],
                                 **({"expires_at": expires_at(config.GUEST_TTL_DAYS)} if is_guest(user) else {})})
    bg.add_task(_go)
    return {"run_id": run_id}


@app.get("/api/runs")
async def list_runs(request: Request):
    user = _user(request)
    out = []
    scoped = team_of(user) is not None
    cleared = float((store().get("profiles", user) or {}).get("runs_cleared_at") or 0)
    for r in store().list("runs", limit=60 if scoped else 30):
        if scoped and r.get("user") != user:
            continue
        if float(r.get("created_at") or r.get("updated_at") or 0) <= cleared:
            continue      # cleared from this list; the run documents themselves are kept
        res = r.get("result") or {}
        s = res.get("state") or {}
        out.append({"id": r["id"], "status": r.get("status"), "request": r.get("request"),
                    "circuit": s.get("circuit"), "driver": s.get("driver_name"),
                    "stops": (res.get("plan") or {}).get("stops"), "updated_at": r.get("updated_at")})
    return {"runs": out}


@app.post("/api/runs/clear")
async def clear_runs(request: Request):
    """Clear the Recent calls list for this account. Nothing is deleted: older calls are just hidden from the list."""
    user = _user(request)
    store().set("profiles", user, {"runs_cleared_at": now(), "updated_at": now()}, merge=True)
    return {"ok": True}


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    user = _user(request)
    r = store().get("runs", run_id)
    if not r:
        raise HTTPException(404, "no such run")
    _own(r, user)
    return {"id": run_id, **r}


def _record_miss(run_id: str, r: dict, now_lap: int, user: str) -> dict:
    miss = strategist.missed_window_cost(r["result"], now_lap)
    store().set("runs", run_id, {"status": "missed_window", "approval": {"by": user, "at": now(), "missed": miss},
                                 "updated_at": now()}, merge=True)
    return miss


@app.post("/api/runs/{run_id}/expire")
async def expire(run_id: str, body: Decision, request: Request):
    """Decision clock: the replay passed the pit window before anyone approved. Nothing is sent; the cost is recorded."""
    user = _user(request)
    r = store().get("runs", run_id)
    if not r or r.get("status") != "awaiting_approval" or body.now_lap is None:
        raise HTTPException(409, "run is not awaiting approval")
    _own(r, user)
    wl = strategist.window_lap(r["result"])
    if body.now_lap > int(r["result"]["state"]["total_laps"]):
        raise HTTPException(400, "lap is past the end of the race")
    if wl is None or body.now_lap <= wl:
        raise HTTPException(409, "the pit window is still open")
    return {"ok": True, "missed": _record_miss(run_id, r, body.now_lap, user)}


@app.post("/api/runs/{run_id}/approve")
async def approve(run_id: str, request: Request, body: Decision | None = None):
    user = _user(request)
    r = store().get("runs", run_id)
    if not r or r.get("status") != "awaiting_approval":
        raise HTTPException(409, "run is not awaiting approval")
    _own(r, user)
    now_lap = body.now_lap if body else None
    if (r.get("request") or {}).get("live"):
        # live call: the deadline check cannot be skipped by leaving the lap out, and the client cannot claim an
        # earlier lap than the replay position this team last saved on the server
        saved = (store().get("profiles", user) or {}).get("live") or {}
        if saved.get("session_key") == (r.get("request") or {}).get("session_key") and saved.get("lap"):
            now_lap = max(now_lap or 0, int(saved["lap"]))
        if now_lap is None:
            raise HTTPException(400, "live calls need the current lap to check the pit window")
    wl = strategist.window_lap(r["result"])
    if now_lap is not None and wl is not None and now_lap > wl:
        # too late: the car is already past pit entry for the planned lap, so the call is never sent
        return {"ok": False, "missed": _record_miss(run_id, r, now_lap, user)}
    brief = r["result"]["brief"]
    token = guards.approval_token(run_id, brief)  # minted only here, by a logged-in human's click
    res = r["result"]
    st = res.get("state", {})
    meta = {"stops": res["plan"]["stops"], "driver": str(st.get("driver_name", "")).title(), "circuit": st.get("circuit"),
            "year": st.get("year"), "lap": st.get("current_lap"), "total": st.get("total_laps"), "approved_by": user,
            "number": st.get("driver"), "now_lap": now_lap or st.get("current_lap"), "live": res.get("live") or {}}
    if is_guest(user):
        # public demo: show what the race engineer would get, but never send it anywhere
        text, _ = guards.scrub_secrets(publisher.format_message(brief, {**meta, "approved_by": "demo guest"}))
        result = {"published": False, "demo": True, "text": text,
                  "reason": "Demo mode: shown here instead of being sent to a real race engineer."}
        store().set("runs", run_id, {"status": "approved", "approval": {"by": user, "at": now(), "publish": result},
                                     "updated_at": now()}, merge=True)
        return {"ok": True, "publish": result}
    chat = None
    try:   # route to the race engineer of this car: car 1 or car 2 of the team in this race
        roster = await call_agent(config.TELEMETRY_URL, "drivers", {"session_key": st.get("session_key")})
        mates = sorted(d["number"] for d in roster.get("drivers", []) if d.get("team") == st.get("team"))
        if st.get("driver") in mates:
            meta["car"] = mates.index(st.get("driver")) + 1
            if len(config.TELEGRAM_ENGINEER_CHATS) >= meta["car"] and st.get("team") == config.TELEGRAM_ENGINEER_TEAM:
                chat = config.TELEGRAM_ENGINEER_CHATS[meta["car"] - 1]
    except Exception:  # noqa: BLE001 - fall back to the default chat
        pass
    result = await publisher.publish(run_id, brief, token, chat_id=chat, meta=meta)
    store().set("runs", run_id, {"status": "published" if result.get("published") else "approved",
                                 "approval": {"by": user, "at": now(), "publish": result},
                                 "updated_at": now()}, merge=True)
    return {"ok": True, "publish": result}


@app.post("/api/runs/{run_id}/reject")
async def reject(run_id: str, body: Reject, request: Request):
    user = _user(request)
    r = store().get("runs", run_id)
    if not r or r.get("status") != "awaiting_approval":
        raise HTTPException(409, "run is not awaiting approval")
    _own(r, user)
    reason = guards.validate_question(body.reason)
    store().set("runs", run_id, {"status": "rejected", "approval": {"by": user, "at": now(), "reason": reason},
                                 "updated_at": now()}, merge=True)
    prof = store().get("profiles", user) or {}
    rej = (prof.get("rejections") or [])[-9:] + [{"run": run_id, "reason": reason,
                                                    "plan": r["result"]["plan"]["stops"]}]
    store().set("profiles", user, {"rejections": rej, "updated_at": now()}, merge=True)
    return {"ok": True}


@app.post("/api/publish")
async def publish_direct(request: Request):
    """Raw publish endpoint. Exists so the approval gate can be attacked directly; it requires a valid token."""
    body = await request.json()
    result = await publisher.publish(str(body.get("run_id", "")), str(body.get("brief", "")),
                                     str(body.get("approval", "")), body.get("chat_id"))
    return result


@app.post("/api/runs/{run_id}/debrief")
async def debrief(run_id: str, request: Request):
    user = _user(request)
    r = store().get("runs", run_id)
    if not r:
        raise HTTPException(404, "no such run")
    _own(r, user)
    return await strategist.debrief(run_id)


@app.get("/api/profile")
async def get_profile(request: Request):
    user = _user(request)
    return {"user": user, **strategist.get_profile(user), **({"team": team_of(user), "team_locked": True} if team_of(user) else {}),
            **({"guest": True, "limits": {"per_hour": config.GUEST_RUNS_PER_HOUR, "per_day": config.GUEST_RUNS_PER_DAY}}
               if is_guest(user) else {})}


@app.post("/api/profile")
async def set_profile(body: Profile, request: Request):
    user = _user(request)
    store().set("profiles", user, {**body.model_dump(exclude_unset=True), "updated_at": now(), **_ttl(user)}, merge=True)
    return {"ok": True}


@app.get("/api/live/state")
async def live_state(request: Request, session_key: int, lap: int, team: str = ""):
    """Replay mode: the race as it stood at the end of `lap`. The telemetry agent reads nothing after it."""
    user = _user(request)
    team = team_of(user) or team      # a team session always sees its own cars as "yours"
    if len(team) > 40:
        raise HTTPException(400, "team name too long")
    r = await call_agent(config.TELEMETRY_URL, "live_state", {"session_key": session_key, "lap": lap, "team": team})
    if not r.get("ok"):
        raise HTTPException(502, r.get("error", "telemetry failed"))
    return r


class Quick(BaseModel):
    session_key: int
    driver: int = Field(ge=1, le=99)
    lap: int = Field(ge=1, le=100)
    current: list[dict] | None = Field(default=None, max_length=4)


@app.post("/api/live/quick")
async def live_quick(body: Quick, request: Request):
    """Instant simulator call when something happens in the race (no LLM, not rate limited, nothing sent)."""
    user = _user(request)
    await _check_driver(user, body.session_key, body.driver)
    cur = [{"pit_lap": int(s["pit_lap"]), "compound": str(s["compound"]).upper()[:12]} for s in (body.current or [])
           if isinstance(s, dict) and "pit_lap" in s and "compound" in s]
    try:
        return await strategist.quick_plan(body.session_key, body.driver, body.lap, cur if body.current is not None else None,
                                           user=user)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:200])


@app.get("/api/live/gaps")
async def live_gaps(request: Request, session_key: int, t: float):
    _user(request)
    if not 0 <= t <= 4 * 3600:
        raise HTTPException(400, "race time out of range")
    r = await call_agent(config.TELEMETRY_URL, "live_gaps", {"session_key": session_key, "race_time": t})
    if not r.get("ok"):
        raise HTTPException(502, r.get("error", "telemetry failed"))
    return r


class Resume(BaseModel):
    year: int = Field(ge=2023, le=2026)
    session_key: int = Field(ge=1000, le=99999)
    lap: int = Field(ge=1, le=100)
    race_time: float = Field(default=0, ge=0, le=6 * 3600)   # seconds since lights out at saved_at
    playing: bool = False
    rate: float = Field(default=1, ge=0.01, le=200)       # race seconds per wall second while playing
    speed: str = Field(default="0", max_length=8)
    saved_at: float = 0                                   # wall clock (ms) when saved


@app.post("/api/live/resume")
async def save_resume(body: Resume, request: Request):
    """Where this pit wall is in its race, so signing out and back in picks the race up again."""
    user = _user(request)
    cur = (store().get("profiles", user) or {}).get("live") or {}
    if body.saved_at and float(cur.get("saved_at") or 0) > body.saved_at:
        return {"ok": True, "stale": True}      # an older save arriving late never rewinds the race
    store().set("profiles", user, {"live": body.model_dump(), "updated_at": now(), **_ttl(user)}, merge=True)
    return {"ok": True}


@app.delete("/api/live/resume")
async def end_race(request: Request):
    """The team ended its race: nothing to resume."""
    user = _user(request)
    store().set("profiles", user, {"live": None, "updated_at": now()}, merge=True)
    return {"ok": True}


@app.get("/api/live/clock")
async def live_clock(request: Request, session_key: int):
    """Navigation only: race time at the start of each lap, so the replay can jump to a typed race time."""
    _user(request)
    r = await call_agent(config.TELEMETRY_URL, "lap_clock", {"session_key": session_key})
    if not r.get("ok"):
        raise HTTPException(502, r.get("error", "telemetry failed"))
    return r


@app.get("/api/live/preset")
async def live_preset(request: Request, session_key: int, driver: int):
    user = _user(request)
    await _check_driver(user, session_key, driver)
    try:
        return await strategist.preset_plan(session_key, driver)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, str(e)[:200])


@app.get("/api/memory")
async def memory(request: Request):
    user = _user(request)
    prof = strategist.get_profile(user)
    if team_of(user):
        prof = {**prof, "team": team_of(user), "team_locked": True}
    if is_guest(user):
        prof = {**prof, "guest": True}
    preds = store().list("predictions", 40)
    if team_of(user):
        preds = [x for x in preds if x.get("user") == user]
    return {"profile": prof, "calibration": store().list("calibration", 20), "predictions": preds[:20]}


@app.get("/api/notes")
async def list_notes(request: Request):
    user = _user(request)
    notes = store().list("notes", 100)
    if team_of(user):
        notes = [n for n in notes if n.get("by") == user]
    return {"notes": notes[:50]}


@app.post("/api/notes")
async def add_note(body: Note, request: Request):
    """Team notes are stored as written (untrusted); the rules agent screens them at retrieval time."""
    user = _user(request)
    nid = f"{int(time.time())}-{user}"
    store().set("notes", nid, {"title": body.title, "text": body.text, "by": user, "updated_at": now(),
                               **({"expires_at": expires_at(config.GUEST_TTL_DAYS)} if is_guest(user) else {})})
    return {"ok": True, "id": nid}
