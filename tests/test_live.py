"""Replay mode: no data from after the current lap may leak into what the pit wall (and the agents) see."""
from pitwall.agents import telemetry as t


def _laps():
    # two cars, 3 laps, car 2 is 1.0 s behind car 1 at every line crossing
    rows = []
    for d, off in ((1, 0.0), (2, 1.0)):
        for n in (1, 2, 3):
            rows.append({"driver_number": d, "lap_number": n, "lap_duration": 90.0,
                         "date_start": f"2024-03-02T15:0{n}:{int(off):02d}+00:00"})
    return rows


def test_tower_ignores_future_laps():
    tower = t._tower(_laps(), 1)
    assert [r["driver"] for r in tower] == [1, 2]
    assert all(r["laps"] <= 1 for r in tower)
    assert tower[1]["gap"] == 1.0


def test_traffic_rejoin_counts_cars_within_pit_loss():
    tower = t._tower(_laps(), 2)
    tr = t._traffic(tower, 1, 20.0)
    assert tr["position"] == 1 and tr["rejoin_position"] == 2 and tr["places_lost"] == 1


def test_track_status_only_reads_messages_up_to_lap():
    rc = [{"lap_number": 5, "date": "a", "message": "SAFETY CAR DEPLOYED", "flag": None},
          {"lap_number": 9, "date": "b", "message": "SAFETY CAR IN THIS LAP", "flag": None}]
    assert t.track_status(rc, 4) == "GREEN"
    assert t.track_status(rc, 5) == "SC"
    assert t.track_status(rc, 9) == "SC"      # still neutralised on the in lap
    assert t.track_status(rc, 10) == "GREEN"


def test_events_hide_the_future():
    rc = [{"lap_number": 12, "message": "SAFETY CAR DEPLOYED", "flag": None}]
    ev = t._events(rc, [], [], _laps(), 3, set(), {}, 50)
    assert all(e["lap"] <= 3 for e in ev)
    assert not any(e["kind"] == "SC" for e in ev)


def test_missing_a_safety_car_window_costs_time():
    from pitwall.agents import strategist
    model = {"deg": {"SOFT": 0.09, "MEDIUM": 0.06, "HARD": 0.04}, "offset": {"SOFT": -0.5, "MEDIUM": 0.0, "HARD": 0.4},
             "life": {"SOFT": 18, "MEDIUM": 28, "HARD": 40}, "source": "test"}
    result = {"state": {"current_lap": 7, "total_laps": 50, "compound": "MEDIUM", "tyre_age": 6,
                        "compounds_used": ["MEDIUM"], "pit_loss": 22.0, "wet": False},
              "model": model, "deg_mult": 1.0, "live": {"track_status": "SC", "pit_loss_now": 11.0},
              "plan": {"stops": [{"pit_lap": 8, "compound": "HARD"}]}}
    assert strategist.window_lap(result) == 8
    miss = strategist.missed_window_cost(result, 10)
    assert miss["cost_s"] is not None and miss["cost_s"] >= 0      # never cheaper to miss it
    assert miss["best_now"][0]["pit_lap"] >= 9


def test_live_approval_without_lap_is_refused(monkeypatch):
    """A live call cannot skip the pit window check by leaving the current lap out."""
    from fastapi.testclient import TestClient
    from pitwall.web import app as webapp
    run = {"status": "awaiting_approval", "user": "team_ferrari", "request": {"live": True, "session_key": 9480},
           "result": {"plan": {"stops": [{"pit_lap": 7, "compound": "HARD"}]}, "brief": "x", "state": {"total_laps": 50}}}

    class S:
        def get(self, col, key):
            return run if col == "runs" else {}
    monkeypatch.setattr(webapp, "store", lambda: S())
    monkeypatch.setattr(webapp, "_user", lambda req: "team_ferrari")
    monkeypatch.setattr(webapp, "_own", lambda r, u: None)
    r = TestClient(webapp.app).post("/api/runs/r1/approve", json={})
    assert r.status_code == 400
