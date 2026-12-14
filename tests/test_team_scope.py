"""Permission scoping: each team signs in to its own pit wall and can only act on its own calls and cars."""
import asyncio
import pytest

from pitwall.common import config, guards


@pytest.fixture()
def app_mod(monkeypatch):
    monkeypatch.setattr(config, "TEAM_PASSWORDS", {"Ferrari": "x", "Red Bull Racing": "y"})
    from pitwall.web import app as appmod
    return appmod


def test_team_session_identity(app_mod):
    assert app_mod.team_slug("Red Bull Racing") == "team_red_bull_racing"
    assert app_mod.team_of("team_ferrari") == "Ferrari"
    assert app_mod.team_of("evaluator") is None          # race control (admin)


def test_team_cannot_touch_another_teams_call(app_mod):
    with pytest.raises(guards.GuardrailViolation):
        app_mod._own({"user": "team_red_bull_racing"}, "team_ferrari")
    app_mod._own({"user": "team_ferrari"}, "team_ferrari")
    app_mod._own({"user": "team_ferrari"}, "evaluator")


def test_team_cannot_call_another_teams_car(app_mod, monkeypatch):
    async def roster(url, skill, args):
        return {"ok": True, "drivers": [{"number": 16, "team": "Ferrari"}, {"number": 1, "team": "Red Bull Racing"}]}
    monkeypatch.setattr(app_mod, "call_agent", roster)
    asyncio.run(app_mod._check_driver("team_ferrari", 9480, 16))
    with pytest.raises(guards.GuardrailViolation):
        asyncio.run(app_mod._check_driver("team_ferrari", 9480, 1))
