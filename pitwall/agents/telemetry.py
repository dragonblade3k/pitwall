"""Telemetry analyst agent (A2A service).

Skills
  list_races(year)                        races in a season with session keys
  race_state(session_key, driver, lap)    everything the strategist needs at a decision lap,
                                          using only data up to that lap (no look-ahead)
  actual_outcome(session_key, driver, lap) what really happened after the decision lap
                                          (used by debriefs and the evaluation harness)
"""
from __future__ import annotations

import statistics as st

from ..common import a2a_util, config, racemodel
from . import openf1

# Approximate pit-lane time loss per circuit (s). Used until enough real stops are seen.
PIT_LOSS_PRIOR = {
    "Sakhir": 23, "Jeddah": 20, "Melbourne": 19, "Suzuka": 22, "Shanghai": 23, "Miami": 20,
    "Imola": 27, "Monte Carlo": 19, "Montreal": 18, "Catalunya": 22, "Spielberg": 20,
    "Silverstone": 20, "Hungaroring": 21, "Spa-Francorchamps": 19, "Zandvoort": 21, "Monza": 24,
    "Baku": 20, "Singapore": 28, "Austin": 21, "Mexico City": 22, "Interlagos": 22,
    "Las Vegas": 21, "Lusail": 26, "Yas Marina Circuit": 22,
}


async def list_races(year: int) -> dict:
    rows = await openf1.get("sessions", year=int(year), session_name="Race")
    return {"races": [{"session_key": r["session_key"], "circuit": r["circuit_short_name"],
                       "country": r["country_name"], "date": r["date_start"][:10]} for r in rows
                      if not r.get("is_cancelled")]}


async def _load(session_key: int):
    sk = int(session_key)
    sess = (await openf1.get("sessions", session_key=sk))[0]
    laps = await openf1.get("laps", session_key=sk)
    stints = await openf1.get("stints", session_key=sk)
    return sess, laps, stints


def _driver_stints(stints, driver):
    return sorted([s for s in stints if s["driver_number"] == driver and s.get("lap_start") is not None],
                  key=lambda s: s["stint_number"])


async def race_state(session_key: int, driver: int, lap: int, during: bool = False) -> dict:
    """during=True is the live replay: the decision is taken while lap `lap` is being driven. Timing data runs to the
    end of the previous lap (that is all a pit wall has), race control messages run to `lap` (a safety car called
    during this lap is known), and boxing at the end of this lap is allowed."""
    sk, driver, lap = int(session_key), int(driver), int(lap)
    rc_lap = lap
    if during:
        lap = lap - 1
    sess, laps, stints = await _load(sk)
    total = max(l["lap_number"] for l in laps)
    if not 3 <= lap < total - 2:
        raise ValueError(f"decision lap must be between 3 and {total - 3}")
    drivers = await openf1.get("drivers", session_key=sk)
    dinfo = next((d for d in drivers if d["driver_number"] == driver), None)
    if dinfo is None:
        raise ValueError(f"driver {driver} not in this race")
    ds = _driver_stints(stints, driver)
    cur = next((s for s in ds if s["lap_start"] <= lap <= (s.get("lap_end") or total)), None)
    if cur is None:
        raise ValueError("driver not running at that lap")
    compound = (cur.get("compound") or "").upper()
    age = (cur.get("tyre_age_at_start") or 0) + (lap - cur["lap_start"])
    used = sorted({(s.get("compound") or "").upper() for s in ds if s["lap_start"] <= lap})
    # Only stints as they were known at the decision lap: clip the future away.
    known = []
    for s in stints:
        if s.get("lap_start") is None or s["lap_start"] > lap:
            continue
        known.append({**s, "lap_end": min(s.get("lap_end") or lap, lap)})
    prior, prior_src = await _history_prior(sess)
    model = racemodel.fit_degradation(laps, known, lap, prior)
    model["prior_from"] = prior_src
    pits = [p for p in await openf1.get("pit", session_key=sk) if p.get("lap_number", 999) < lap]
    durations = [p["pit_duration"] for p in pits if p.get("pit_duration") and 15 < p["pit_duration"] < 40]
    circuit = sess["circuit_short_name"]
    if len(durations) >= 3:
        pit_loss, pit_src = round(st.median(durations), 1), f"median of {len(durations)} stops so far"
    else:
        pit_loss, pit_src = PIT_LOSS_PRIOR.get(circuit, 22), "circuit prior"
    trend = racemodel.driver_stint_trend([l for l in laps if l["driver_number"] == driver], cur, lap)
    rc = [r for r in await openf1.get("race_control", session_key=sk) if (r.get("lap_number") or 0) <= rc_lap]
    rc_msgs = [{"id": f"RC-L{r.get('lap_number')}-{i}", "lap": r.get("lap_number"), "category": r.get("category"),
                "flag": r.get("flag"), "text": r.get("message", "")} for i, r in enumerate(rc)
               if r.get("category") in ("SafetyCar", "Flag", "Other", "Drs") and r.get("message")][-25:]
    weather = await openf1.get("weather", session_key=sk)
    wx = [w for w in weather if w.get("date", "") <= _lap_time(laps, lap)] or weather[:1]
    wet = any(w.get("rainfall") for w in wx[-10:]) or compound in ("INTERMEDIATE", "WET")
    last = wx[-1] if wx else {}
    status = track_status(rc, rc_lap)
    pit_loss_now = round(pit_loss * PIT_LOSS_FACTOR[status], 1)
    tower = _tower(laps, lap if during else max(1, lap - 1))
    traffic = _traffic(tower, driver, pit_loss_now)
    my_laps = sorted([l for l in laps if l["driver_number"] == driver and l["lap_number"] <= lap and l.get("lap_duration")],
                     key=lambda l: l["lap_number"])[-5:]
    return {
        "session_key": sk, "circuit": circuit, "country": sess["country_name"], "year": sess["year"],
        "driver": driver, "driver_name": dinfo.get("full_name") or dinfo.get("name_acronym"),
        "team": dinfo.get("team_name"), "current_lap": lap, "total_laps": total,
        "compound": compound, "tyre_age": age, "compounds_used": used, "stops_so_far": len(ds[:ds.index(cur)]),
        "pit_loss": pit_loss, "pit_loss_source": pit_src, "wet": bool(wet),
        "track_status": status, "pit_loss_now": pit_loss_now, "traffic": traffic, "view_lap": rc_lap,
        "model": model, "driver_trend_s_per_lap": None if trend is None else round(trend, 4),
        "last_laps": [{"lap": l["lap_number"], "time": l["lap_duration"]} for l in my_laps],
        "race_control": rc_msgs,
        "weather": {"id": "WX-1", "track_temp": last.get("track_temperature"), "air_temp": last.get("air_temperature"),
                    "rainfall": bool(last.get("rainfall"))},
    }


async def _history_prior(sess: dict) -> tuple[dict | None, str]:
    """Fit degradation and tyre life from last year's race at the same circuit (no look-ahead: it is in the past)."""
    try:
        prev = [r for r in await openf1.get("sessions", year=int(sess["year"]) - 1, session_name="Race")
                if r["circuit_short_name"] == sess["circuit_short_name"] and not r.get("is_cancelled")]
        if not prev:
            return None, "defaults"
        psk = prev[0]["session_key"]
        plaps = await openf1.get("laps", session_key=psk)
        pstints = await openf1.get("stints", session_key=psk)
        return racemodel.history_prior(plaps, pstints), f"{sess['year'] - 1} {sess['circuit_short_name']} race (session {psk})"
    except Exception:  # noqa: BLE001 - history is optional
        return None, "defaults"


def _lap_time(laps, lap):
    rows = [l for l in laps if l["lap_number"] == lap and l.get("date_start")]
    return rows[0]["date_start"] if rows else "9999"


# ---------------------------------------------------------------- live race replay
# Everything below is computed from data up to the requested lap only. The replay clock lives in the UI;
# the server never returns anything from a later lap, so the agents cannot see the future.

# Cheaper stops under neutralisation: the field is slow, so the pit lane costs less relative time.
# Approximations (teams quote roughly half the green flag loss under SC); a red flag allows a free tyre change.
PIT_LOSS_FACTOR = {"GREEN": 1.0, "VSC": 0.6, "SC": 0.5, "RED": 0.0}


def track_status(rc: list[dict], lap: int) -> str:
    """Neutralisation state at the end of `lap`, from race control messages up to that lap."""
    status = "GREEN"
    for r in sorted((r for r in rc if (r.get("lap_number") or 0) <= lap), key=lambda r: r.get("date") or ""):
        m, flag, lp = (r.get("message") or "").upper(), (r.get("flag") or "").upper(), r.get("lap_number") or 0
        if "VIRTUAL SAFETY CAR DEPLOYED" in m:
            status = "VSC"
        elif "SAFETY CAR DEPLOYED" in m:
            status = "SC"
        elif "VSC ENDING" in m or ("SAFETY CAR IN THIS LAP" in m and lp < lap):
            status = "GREEN"
        elif flag == "RED":
            status = "RED" if lp == lap else status
        elif flag == "GREEN" and status == "RED":
            status = "GREEN"
        elif flag in ("GREEN", "CLEAR") and status == "VSC" and lp < lap:
            status = "GREEN"
    if status == "SC":
        # SC "in this lap" at the current lap still counts as SC (pit window open)
        pass
    return status


def _ts(s: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _tower(laps: list[dict], lap: int) -> list[dict]:
    """Running order at the end of `lap`: laps completed and the time each car last crossed the line."""
    by: dict[int, dict[int, dict]] = {}
    for l in laps:
        by.setdefault(l["driver_number"], {})[l["lap_number"]] = l
    rows = []
    for d, ls in by.items():
        best = None
        for n in sorted(ls):
            if n > lap:
                break
            cur, nxt = ls[n], ls.get(n + 1)
            t = None
            if nxt and nxt.get("date_start") and n + 1 <= lap + 1:
                t = _ts(nxt["date_start"])
            elif cur.get("date_start") and cur.get("lap_duration"):
                t = _ts(cur["date_start"]) + cur["lap_duration"]
            if t is not None:
                best = (n, t, cur.get("lap_duration"))
        if best:
            rows.append({"driver": d, "laps": best[0], "t": best[1], "last_lap": best[2]})
    rows.sort(key=lambda r: (-r["laps"], r["t"]))
    if not rows:
        return []
    lead = rows[0]
    for i, r in enumerate(rows):
        r["pos"] = i + 1
        down = lead["laps"] - r["laps"]
        r["gap"] = f"+{down} lap{'s' if down > 1 else ''}" if down else (0.0 if i == 0 else round(r["t"] - lead["t"], 1))
        prev = rows[i - 1] if i else None
        r["interval"] = None if not prev else (round(r["t"] - prev["t"], 1) if prev["laps"] == r["laps"] else "lap")
    return rows


def _traffic(tower: list[dict], driver: int, loss: float) -> dict | None:
    """Where a car rejoins if it boxes at the end of this lap, from the current gaps (no future data)."""
    me = next((r for r in tower if r["driver"] == driver), None)
    if not me:
        return None
    same = [r for r in tower if r["laps"] == me["laps"] and r["driver"] != driver]
    t_out = me["t"] + loss
    ahead = [r for r in same if r["t"] <= t_out]
    passed = [r for r in ahead if r["t"] > me["t"]]
    new_pos = me["pos"] + len(passed)
    car_ahead = max(ahead, key=lambda r: r["t"]) if ahead else None
    car_behind = min((r for r in same if r["t"] > t_out), key=lambda r: r["t"], default=None)
    return {"position": me["pos"], "pit_loss_used": loss, "rejoin_position": new_pos, "places_lost": len(passed),
            "rejoin_behind": car_ahead and car_ahead["driver"], "gap_to_car_ahead": car_ahead and round(t_out - car_ahead["t"], 1),
            "rejoin_ahead_of": car_behind and car_behind["driver"],
            "gap_to_car_behind": car_behind and round(car_behind["t"] - t_out, 1)}


EMOJI = {"SC": "🚗", "VSC": "🐢", "RED": "🔴", "YELLOW": "🟡", "RAIN": "🌧️", "PIT": "🛞", "PENALTY": "⚖️",
         "RETIRED": "💥", "FINISH": "🏁", "START": "🚦"}


def _events(rc: list[dict], weather: list[dict], pits: list[dict], laps: list[dict], lap: int, team: set[int],
            names: dict[int, str], total: int) -> list[dict]:
    ev = [{"lap": 1, "kind": "START", "text": "Lights out"}]
    for r in rc:
        lp, m, flag = r.get("lap_number") or 0, (r.get("message") or "").upper(), (r.get("flag") or "").upper()
        if lp > lap or not m:
            continue
        if "VIRTUAL SAFETY CAR DEPLOYED" in m:
            ev.append({"lap": lp, "kind": "VSC", "text": "Virtual safety car"})
        elif "SAFETY CAR DEPLOYED" in m:
            ev.append({"lap": lp, "kind": "SC", "text": "Safety car deployed"})
        elif flag == "RED":
            ev.append({"lap": lp, "kind": "RED", "text": "Red flag"})
        elif "DOUBLE YELLOW" in m:
            ev.append({"lap": lp, "kind": "YELLOW", "text": r.get("message").title()[:60]})
        elif "PENALTY" in m and "NO FURTHER" not in m and any(f"CAR {n} " in m for n in team):
            ev.append({"lap": lp, "kind": "PENALTY", "text": r.get("message")[:80]})
        elif "CHEQUERED" in m or flag == "CHEQUERED":
            ev.append({"lap": lp, "kind": "FINISH", "text": "Chequered flag"})
    t_end = _lap_time(laps, lap + 1)
    rain = next((w for w in weather if w.get("rainfall") and w.get("date", "") <= t_end), None)
    if rain:
        rl = max((l["lap_number"] for l in laps if l.get("date_start") and l["date_start"] <= rain["date"]), default=1)
        ev.append({"lap": rl, "kind": "RAIN", "text": "Rain reported"})
    for p in pits:
        if p.get("driver_number") in team and (p.get("lap_number") or 999) < lap:
            ev.append({"lap": p["lap_number"], "kind": "PIT", "text": f"{names.get(p['driver_number'], p['driver_number'])} pitted"})
    seen, out = set(), []
    for e in sorted(ev, key=lambda e: e["lap"]):
        k = (e["lap"], e["kind"])
        if k in seen and e["kind"] not in ("PIT", "PENALTY"):
            continue
        seen.add(k)
        out.append({**e, "emoji": EMOJI[e["kind"]]})
    return out


async def live_state(session_key: int, lap: int, team: str = "") -> dict:
    """The race as the pit wall sees it at the end of `lap`. Nothing after `lap` is read or returned."""
    sk, lap = int(session_key), int(lap)
    sess, laps, stints = await _load(sk)
    total = max(l["lap_number"] for l in laps)
    lap = max(1, min(lap, total))
    drv = await openf1.get("drivers", session_key=sk)
    info = {d["driver_number"]: d for d in drv}
    names = {n: (d.get("name_acronym") or str(n)) for n, d in info.items()}
    mine = {n for n, d in info.items() if team and (d.get("team_name") or "").lower() == team.lower()}
    rc = await openf1.get("race_control", session_key=sk)
    pits_all = await openf1.get("pit", session_key=sk)
    weather = await openf1.get("weather", session_key=sk)
    # The pit wall view at lap N is the moment the leader starts lap N: order and gaps from the end of lap N-1,
    # stops completed before lap N, track status and messages up to lap N. A stop on lap N is still a decision.
    pits = [p for p in pits_all if (p.get("lap_number") or 999) < lap]
    durations = [p["pit_duration"] for p in pits if p.get("pit_duration") and 15 < p["pit_duration"] < 40]
    pit_loss = round(st.median(durations), 1) if len(durations) >= 3 else PIT_LOSS_PRIOR.get(sess["circuit_short_name"], 22)
    status = track_status(rc, lap)
    loss_now = round(pit_loss * PIT_LOSS_FACTOR[status], 1)
    tower = _tower(laps, max(1, lap - 1))
    rows = []
    for r in tower:
        d = r["driver"]
        ds = _driver_stints(stints, d)
        started = [x for x in ds if x["lap_start"] <= lap]
        cur_known = started[-1] if started else None
        comp = ((cur_known or {}).get("compound") or "").upper() or None
        age = None if not cur_known else (cur_known.get("tyre_age_at_start") or 0) + max(0, min(lap, r["laps"] + 1) - cur_known["lap_start"])
        di = info.get(d, {})
        rows.append({"pos": r["pos"], "driver": d, "code": names.get(d), "name": di.get("full_name"),
                     "team": di.get("team_name"), "colour": di.get("team_colour"), "gap": r["gap"], "interval": r["interval"],
                     "compound": comp, "tyre_age": age, "stops": len([p for p in pits if p.get("driver_number") == d]),
                     "pitted_this_lap": any(p.get("driver_number") == d and p.get("lap_number") == lap - 1 for p in pits),
                     "last_lap": r["last_lap"], "mine": d in mine,
                     "out": r["laps"] < lap - 3})
    yours = []
    for d in sorted(mine, key=lambda n: next((r["pos"] for r in tower if r["driver"] == n), 99)):
        tr = _traffic(tower, d, loss_now)
        if tr:
            tr["rejoin_behind_code"] = names.get(tr["rejoin_behind"]) if tr.get("rejoin_behind") else None
            tr["rejoin_ahead_of_code"] = names.get(tr["rejoin_ahead_of"]) if tr.get("rejoin_ahead_of") else None
        yours.append({"driver": d, "code": names.get(d), "name": info.get(d, {}).get("full_name"), "traffic": tr})
    teams = sorted({d.get("team_name") for d in drv if d.get("team_name")})
    # race clock: time since the leader started lap 1, at the start of this lap
    starts = [_ts(l["date_start"]) for l in laps if l["lap_number"] == 1 and l.get("date_start")]
    t0 = min(starts) if starts else None
    race_time = round(tower[0]["t"] - t0, 1) if (tower and t0 and lap > 1) else 0.0
    return {"session_key": sk, "circuit": sess["circuit_short_name"], "country": sess["country_name"], "year": sess["year"],
            "lap": lap, "total_laps": total, "track_status": status, "race_time_s": race_time, "pit_loss": pit_loss, "pit_loss_now": loss_now,
            "tower": rows, "your_drivers": yours, "events": _events(rc, weather, pits_all, laps, lap, mine, names, total),
            "teams": teams}


async def lap_clock(session_key: int) -> dict:
    """Race time at the start of every lap (leader's line crossings). Used only by the replay UI to jump to a
    typed race time; it is never passed to the strategy agents."""
    sk = int(session_key)
    _, laps, _ = await _load(sk)
    starts = {}
    for l in laps:
        if l.get("date_start"):
            n = l["lap_number"]
            t = _ts(l["date_start"])
            starts[n] = min(starts.get(n, t), t)
    t0 = starts.get(1)
    return {"lap_starts": [[n, round(starts[n] - t0, 1)] for n in sorted(starts)] if t0 else []}


_GAPS: dict[int, tuple] = {}


async def live_gaps(session_key: int, race_time: float) -> dict:
    """Gaps between line crossings, every few seconds: OpenF1 intervals up to `race_time` seconds after lights
    out, nothing later. For the timing tower only; the strategy agents use lap data."""
    sk = int(session_key)
    if sk not in _GAPS:
        _, laps, _ = await _load(sk)
        starts = [_ts(l["date_start"]) for l in laps if l["lap_number"] == 1 and l.get("date_start")]
        rows = sorted(((_ts(r["date"]), r) for r in await openf1.get("intervals", session_key=sk) if r.get("date")),
                      key=lambda x: x[0])
        _GAPS[sk] = (min(starts) if starts else None, rows)
    t0, rows = _GAPS[sk]
    if t0 is None:
        return {"gaps": {}}
    now = t0 + float(race_time)
    import bisect
    keys = [t for t, _ in rows]
    i = bisect.bisect_right(keys, now)
    latest: dict[str, dict] = {}   # string keys: A2A data parts are protobuf Structs
    for t, r in rows[max(0, i - 400):i]:          # the last few hundred samples cover every car
        latest[str(r["driver_number"])] = {"gap": r.get("gap_to_leader"), "interval": r.get("interval"), "age_s": round(now - t, 1)}
    return {"gaps": latest}


async def actual_outcome(session_key: int, driver: int, lap: int) -> dict:
    sk, driver, lap = int(session_key), int(driver), int(lap)
    sess, laps, stints = await _load(sk)
    ds = _driver_stints(stints, driver)
    later = [s for s in ds if s["lap_start"] > lap]
    nxt = later[0] if later else None
    return {"next_pit_lap": None if nxt is None else nxt["lap_start"] - 1,
            "next_compound": None if nxt is None else (nxt.get("compound") or "").upper(),
            "stops_after_lap": len(later),
            "actual_stints": [{"compound": (s.get("compound") or "").upper(), "lap_start": s["lap_start"],
                               "lap_end": s.get("lap_end")} for s in ds]}


async def drivers(session_key: int) -> dict:
    sk = int(session_key)
    laps = await openf1.get("laps", session_key=sk)
    rows = await openf1.get("drivers", session_key=sk)
    return {"total_laps": max(l["lap_number"] for l in laps),
            "drivers": sorted([{"number": d["driver_number"], "name": d.get("full_name"), "acronym": d.get("name_acronym"),
                                "team": d.get("team_name")} for d in rows], key=lambda d: d["number"])}


async def handle(skill: str, args: dict) -> dict:
    if skill == "drivers":
        return await drivers(args["session_key"])
    if skill == "list_races":
        return await list_races(int(args.get("year", 2024)))
    if skill == "race_state":
        return await race_state(args["session_key"], args["driver"], args["lap"], bool(args.get("during")))
    if skill == "live_gaps":
        return await live_gaps(args["session_key"], args["race_time"])
    if skill == "lap_clock":
        return await lap_clock(args["session_key"])
    if skill == "live_state":
        return await live_state(args["session_key"], args["lap"], args.get("team", ""))
    if skill == "actual_outcome":
        return await actual_outcome(args["session_key"], args["driver"], args["lap"])
    raise ValueError(skill)


def app():
    card = a2a_util.make_card(
        "Pit Wall Telemetry Analyst",
        "Reads OpenF1 timing data and fits tyre degradation, pit loss and race state at a decision lap.",
        config.PUBLIC_URL or config.TELEMETRY_URL,
        [("list_races", "List races", "Races of a season with OpenF1 session keys"),
         ("drivers", "Drivers", "Drivers and race length for a session"),
         ("race_state", "Race state at a lap", "Tyres, degradation model, pit loss, race control and weather up to a lap"),
         ("live_gaps", "Live gaps", "Gap to leader and interval every few seconds, up to a race time (timing tower)"),
         ("lap_clock", "Lap clock", "Race time at the start of each lap (replay navigation only)"),
         ("live_state", "Live race state", "Running order, gaps, tyres, track status and events up to a lap (replay mode)"),
         ("actual_outcome", "Actual outcome", "What the driver really did after a lap (debrief and evaluation)")])
    return a2a_util.build_agent_app(card, handle)
