import base64
import json

from fastapi.testclient import TestClient

from pitwall.ops import cutoff


def _push(update):
    return {"message": {"data": base64.b64encode(json.dumps(update).encode()).decode()}}


def test_decide():
    assert cutoff.decide({"costAmount": 5.01, "budgetAmount": 5}) == 1
    assert cutoff.decide({"costAmount": 10, "budgetAmount": 5}) == 2
    assert cutoff.decide({"costAmount": 2.5, "budgetAmount": 5}) == 0
    assert cutoff.decide({}) == 0


def test_dry_run_never_cuts(monkeypatch):
    called = []
    monkeypatch.setattr(cutoff, "cut_off", lambda c: called.append(1))
    r = TestClient(cutoff.app).post("/", json=_push({"costAmount": 12, "budgetAmount": 5, "dryRun": True})).json()
    assert r["level"] == 2 and r["dry_run"] and not called


def test_under_budget_no_action():
    r = TestClient(cutoff.app).post("/", json=_push({"costAmount": 1, "budgetAmount": 5})).json()
    assert r["level"] == 0 and "services" not in r


def test_showcase_flag_and_gate(monkeypatch, tmp_path):
    from pitwall.common import config, store as st
    from pitwall.web import app as webapp
    monkeypatch.setattr(config, "STORE_BACKEND", "json")
    r = TestClient(cutoff.app).post("/", json=_push({"costAmount": 5, "budgetAmount": 5})).json()
    assert r["level"] == 1
    assert st.store().get("ops", "status")["showcase"] is True
    webapp._SHOW["at"] = 0
    c = TestClient(webapp.app)
    assert c.get("/", follow_redirects=False).status_code == 302
    assert c.get("/api/races").status_code == 503
    st.store().set("ops", "status", {"showcase": False})
    webapp._SHOW["at"] = 0
    assert c.get("/", follow_redirects=False).status_code == 200
