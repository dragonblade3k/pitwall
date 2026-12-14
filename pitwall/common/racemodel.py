"""Tyre degradation fit and race strategy simulator (deterministic, no LLM).

Lap time model for one lap on compound c at tyre age a:
    t = base + offset[c] + deg[c] * a + cliff(c, a)
cliff adds a growing penalty once a stint runs past the compound's usable life.
Fuel burn affects every plan equally, so it is removed from the fit and ignored
in the comparison. A pit stop costs pit_loss seconds.
"""
from __future__ import annotations

import itertools
import statistics as st

DRY = ("SOFT", "MEDIUM", "HARD")
PRIOR_DEG = {"SOFT": 0.085, "MEDIUM": 0.055, "HARD": 0.035}      # s per lap of tyre age
PRIOR_OFFSET = {"SOFT": -0.55, "MEDIUM": 0.0, "HARD": 0.45}       # s vs medium on fresh tyres
TYRE_LIFE = {"SOFT": 22, "MEDIUM": 32, "HARD": 45}               # laps before the cliff
MIN_DEG = 0.012                                                   # floor for a fitted slope
MAX_DEG = 0.15                                                    # ceiling for a fitted slope
SHRINK_K = 3                                                      # prior weight, in stints
FUEL_EFFECT = 0.055                                               # s per lap of fuel burned


def _slope(xs: list[float], ys: list[float]) -> float | None:
    """Theil-Sen slope: median of pairwise slopes, robust to traffic and yellow-flag laps."""
    if len(xs) < 5:
        return None
    pairs = [(ys[j] - ys[i]) / (xs[j] - xs[i]) for i in range(len(xs)) for j in range(i + 1, len(xs)) if xs[j] != xs[i]]
    return st.median(pairs) if pairs else None


def fit_degradation(laps: list[dict], stints: list[dict], upto_lap: int, prior: dict | None = None) -> dict:
    """Fit per-compound degradation from every car's clean laps up to `upto_lap`.

    laps:   OpenF1 /laps rows (driver_number, lap_number, lap_duration, is_pit_out_lap)
    stints: OpenF1 /stints rows (driver_number, compound, lap_start, lap_end, tyre_age_at_start)
    """
    by_driver: dict[int, dict[int, dict]] = {}
    for l in laps:
        if l.get("lap_duration") and l["lap_number"] <= upto_lap:
            by_driver.setdefault(l["driver_number"], {})[l["lap_number"]] = l
    slopes: dict[str, list[float]] = {c: [] for c in DRY}
    level: dict[str, list[float]] = {c: [] for c in DRY}
    for s in stints:
        comp = (s.get("compound") or "").upper()
        if comp not in DRY or s.get("lap_start") is None:
            continue
        dl = by_driver.get(s["driver_number"], {})
        end = min(s.get("lap_end") or upto_lap, upto_lap)
        pts = []
        for lap_no in range(s["lap_start"] + 1, end):  # skip out-lap and in-lap
            l = dl.get(lap_no)
            if not l or l.get("is_pit_out_lap"):
                continue
            age = (s.get("tyre_age_at_start") or 0) + (lap_no - s["lap_start"])
            pts.append((age, l["lap_duration"] + FUEL_EFFECT * lap_no, lap_no))
        if len(pts) < 8:
            continue
        med = st.median(p[1] for p in pts)
        clean = [p for p in pts if p[1] < med * 1.025]       # drop traffic, SC and VSC laps
        sl = _slope([p[0] for p in clean], [p[1] for p in clean])
        if sl is not None and -0.05 < sl < 0.4:
            slopes[comp].append(sl)
            level[comp].append(st.median(p[1] - sl * p[0] for p in clean))
    pdeg = (prior or {}).get("deg") or PRIOR_DEG
    poff = (prior or {}).get("offset") or PRIOR_OFFSET
    deg, offset, n = {}, {}, {}
    for c in DRY:
        n[c] = len(slopes[c])
        # Shrink the fitted value toward the prior (few early stints are noisy), then clamp to a physical range:
        # tyres never get faster with age, and >0.15 s/lap per lap of age is not a sustainable stint.
        prior_c = max(MIN_DEG, min(MAX_DEG, pdeg[c]))
        if len(slopes[c]) >= 2:
            k = SHRINK_K
            fit = (len(slopes[c]) * st.median(slopes[c]) + k * prior_c) / (len(slopes[c]) + k)
            deg[c] = round(max(MIN_DEG, min(MAX_DEG, fit)), 4)
        else:
            deg[c] = round(prior_c, 4)
    base_levels = {c: st.median(level[c]) for c in DRY if len(level[c]) >= 2}
    if "MEDIUM" in base_levels:
        ref = base_levels["MEDIUM"]
        for c in DRY:
            offset[c] = round(base_levels[c] - ref, 3) if c in base_levels else poff[c]
    else:
        offset = dict(poff)
    src = "history" if prior else "prior"
    return {"deg": deg, "offset": offset, "samples": n, "life": dict((prior or {}).get("life") or TYRE_LIFE),
            "source": {c: ("fitted" if n[c] >= 2 else src) for c in DRY}}


def history_prior(laps: list[dict], stints: list[dict]) -> dict:
    """Degradation and usable tyre life learned from a previous full race at the same circuit."""
    total = max((l["lap_number"] for l in laps), default=0)
    full = fit_degradation(laps, stints, total) if total else None
    lengths: dict[str, list[int]] = {c: [] for c in DRY}
    for s in stints:
        c = (s.get("compound") or "").upper()
        if c in DRY and s.get("lap_start") and s.get("lap_end") and s["lap_end"] < total:  # completed stints only
            lengths[c].append((s.get("tyre_age_at_start") or 0) + s["lap_end"] - s["lap_start"] + 1)
    life = {}
    for c in DRY:
        v = sorted(lengths[c])
        life[c] = max(v) if len(v) >= 3 else TYRE_LIFE[c]   # longest completed stint last year
    return {"deg": full["deg"] if full else dict(PRIOR_DEG), "deg_source": full["source"] if full else {},
            "offset": full["offset"] if full else dict(PRIOR_OFFSET), "life": life,
            "life_samples": {c: len(lengths[c]) for c in DRY}}


def driver_stint_trend(laps: list[dict], stint: dict, upto_lap: int) -> float | None:
    """Observed degradation slope of one driver's current stint (s/lap of age)."""
    pts = []
    for l in laps:
        ln = l["lap_number"]
        if l.get("lap_duration") and stint["lap_start"] < ln <= upto_lap and not l.get("is_pit_out_lap"):
            pts.append((ln - stint["lap_start"], l["lap_duration"] + FUEL_EFFECT * ln))
    if len(pts) < 6:
        return None
    med = st.median(p[1] for p in pts)
    clean = [p for p in pts if p[1] < med * 1.025]
    return _slope([p[0] for p in clean], [p[1] for p in clean])


def life_of(model: dict, compound: str) -> int:
    return int((model.get("life") or {}).get(compound) or TYRE_LIFE[compound])


def stint_time(compound: str, start_age: int, laps: int, model: dict, deg_mult: float = 1.0) -> float:
    d = model["deg"][compound] * deg_mult
    life = life_of(model, compound)
    total = 0.0
    for i in range(laps):
        age = start_age + i
        total += model["offset"][compound] + d * age
        if age > life:
            total += 0.25 * (age - life) ** 1.3
    return total


def evaluate_plan(plan: dict, state: dict, model: dict, deg_mult: float = 1.0) -> dict:
    """Score a plan and list rule or physics violations.

    plan:  {"stops": [{"pit_lap": int, "compound": str}, ...]}
    state: {"current_lap", "total_laps", "compound", "tyre_age", "compounds_used", "pit_loss", "wet"}
    """
    cur, total = state["current_lap"], state["total_laps"]
    issues: list[str] = []
    stops = sorted(plan.get("stops", []), key=lambda s: s["pit_lap"])
    comp, age, lap = state["compound"], state["tyre_age"], cur
    used = set(state.get("compounds_used", [])) | {comp}
    t = 0.0
    stints = []
    for s in stops:
        pl, nc = int(s["pit_lap"]), str(s["compound"]).upper()
        if pl <= cur:
            issues.append(f"pit lap {pl} is not after the current lap {cur}")
            continue
        if pl >= total:
            issues.append(f"pit lap {pl} is on or after the final lap {total}")
            continue
        if nc not in DRY:
            issues.append(f"unknown compound {nc}")
            continue
        n = pl - lap
        t += stint_time(comp, age, n, model, deg_mult)
        stints.append((comp, age, age + n))
        # a stop at the end of the next lap can use the neutralised pit loss (SC, VSC or red flag), if any
        t += state.get("pit_loss_now", state["pit_loss"]) if pl == cur + 1 else state["pit_loss"]
        comp, age, lap = nc, 0, pl
        used.add(nc)
    n = total - lap
    t += stint_time(comp, age, n, model, deg_mult)
    stints.append((comp, age, age + n))
    for c, a0, a1 in stints:
        life = life_of(model, c)
        if a1 > round(life * 1.15):
            issues.append(f"{c} stint reaches tyre age {a1}, past its usable life of about {life} laps")
    if not state.get("wet") and len(used & set(DRY)) < 2:
        issues.append("dry race: at least two different dry compounds must be used (two-compound rule)")
    return {"race_time_s": round(t, 2), "issues": issues, "stints": stints, "compounds_used": sorted(used)}


def best_plans(state: dict, model: dict, deg_mult: float = 1.0, top: int = 3) -> list[dict]:
    """Exhaustive search over 0 to 2 further stops; returns the fastest valid plans."""
    cur, total = state["current_lap"], state["total_laps"]
    laps = range(cur + 1, total)
    found = []
    for k in (0, 1, 2):
        for pls in itertools.combinations(laps, k):
            if any(b - a < 5 for a, b in zip((cur,) + pls, pls)):
                continue
            for comps in itertools.product(DRY, repeat=k):
                plan = {"stops": [{"pit_lap": p, "compound": c} for p, c in zip(pls, comps)]}
                ev = evaluate_plan(plan, state, model, deg_mult)
                if not ev["issues"]:
                    found.append((ev["race_time_s"], plan))
    found.sort(key=lambda x: x[0])
    out, seen = [], set()
    for tm, p in found:
        key = (len(p["stops"]), tuple(s["compound"] for s in p["stops"]))
        if key in seen:
            continue
        seen.add(key)
        out.append({**p, "race_time_s": tm})
        if len(out) >= top:
            break
    return out
