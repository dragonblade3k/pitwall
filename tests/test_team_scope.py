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


def test_guest_is_its_own_sandbox(monkeypatch):
    """Demo guests act as their team but are walled off from the real team account and from each other."""
    from pitwall.common import config
    from pitwall.web import app as webapp
    monkeypatch.setattr(config, "TEAM_PASSWORDS", {"Ferrari": "x"})
    g = webapp.team_slug("Ferrari") + webapp.GUEST_SEP + "abcd1234"
    assert webapp.is_guest(g) and webapp.team_of(g) == "Ferrari"
    assert not webapp.is_guest(webapp.team_slug("Ferrari"))
    import pytest
    from pitwall.common.guards import GuardrailViolation
    with pytest.raises(GuardrailViolation):
        webapp._own({"user": webapp.team_slug("Ferrari")}, g)


def test_guest_daily_cap(monkeypatch):
    from pitwall.common import config, store as st
    from pitwall.common.guards import GuardrailViolation
    counts = {}

    class S:
        def incr(self, coll, doc, field="n"):
            counts[doc] = counts.get(doc, 0) + 1
            return counts[doc]
    monkeypatch.setattr(st, "store", lambda: S())
    monkeypatch.setattr(config, "GUEST_RUNS_PER_DAY", 2)
    st.guest_limit("team_ferrari~ga")
    st.guest_limit("team_ferrari~gb")
    import pytest
    with pytest.raises(GuardrailViolation):
        st.guest_limit("team_ferrari~gc")
