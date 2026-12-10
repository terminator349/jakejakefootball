"""Checks for free agents (task 7.2). No API key needed."""

import pytest
from starlette.testclient import TestClient

from agents import free_agency, league_db, offseason, saves, season
from agents.league_db import connect, load_league
from tests.test_offseason import check_rosters, finish_season


def our_roster():
    return [p for p in load_league()["players"] if p["team_id"] == "HAR"]


def test_a_new_game_starts_with_a_pool_at_every_position(scratch_db):
    pool = free_agency.available()
    assert len(pool) == free_agency.STARTING_POOL * 11
    assert {a["position"] for a in pool} == set(load_league()["rules"]["starters_per_position"])
    assert all(a["ask"] >= 1.0 and 1 <= a["years"] <= 2 for a in pool)
    names = {p["name"] for p in load_league()["players"]}
    assert not names & {a["name"] for a in pool}


def test_signing_puts_him_on_the_roster_at_his_price(scratch_db):
    cheapest = min(free_agency.available(), key=lambda a: a["ask"])
    before = len(our_roster())
    free_agency.sign(cheapest["id"], "HAR")
    him = next(p for p in our_roster() if p["id"] == cheapest["id"])
    assert len(our_roster()) == before + 1
    assert (him["salary"], him["contract_years"], him["ratings"]) == (cheapest["ask"], cheapest["years"],
                                                                     cheapest["ratings"])
    assert cheapest["id"] not in {a["id"] for a in free_agency.available()}
    assert free_agency.signed_ids() == {cheapest["id"]}
    with pytest.raises(ValueError, match="isn't an unsigned free agent"):
        free_agency.sign(cheapest["id"], "MES")


def test_the_cap_and_the_roster_limit_refuse_a_signing(scratch_db):
    agent = free_agency.available()[0]
    payroll = sum(p["salary"] for p in our_roster())
    db = connect()
    with db:  # a cap just under his price above our payroll, and a roster maximum we're already at
        db.execute("UPDATE rules SET value = ? WHERE key = 'salary_cap'", (str(payroll + agent["ask"] - 0.01),))
        db.execute("UPDATE rules SET value = ? WHERE key = 'roster_max'", (str(len(our_roster())),))
    db.close()
    with pytest.raises(ValueError, match="roster is full.*hard cap"):
        free_agency.sign(agent["id"], "HAR")
    assert agent["id"] in {a["id"] for a in free_agency.available()}


def test_rivals_sign_starters_between_weeks(scratch_db):
    news = []
    for _ in range(4):
        for game in season.games(season.current_week()):
            season.record_result(game["id"], 24, 17)
        season.advance_week()
        news += free_agency.between_weeks()
    assert news and all("signed free agent" in line for line in news)
    signed = free_agency.signed_ids()
    assert len(signed) == len(news) and not signed & {p["id"] for p in our_roster()}  # the rivals sign, not us
    check_rosters(load_league())
    shown = [line for w in range(2, season.current_week() + 1) for line in free_agency.news(w)]
    assert sorted(shown) == sorted(news)  # each week's signings are on that week's screen


def test_the_offseason_refills_the_pool(scratch_db):
    starting = {a["id"] for a in free_agency.available()}
    finish_season()
    plan = offseason.preview()
    offseason.next_season(re_sign=[])
    pool = {a["id"]: a for a in free_agency.available()}
    assert not starting & set(pool)  # last summer's unsigned are gone
    ours = [p for p in plan["expiring"]]
    assert all(p["id"] in pool and pool[p["id"]]["last_team_id"] == "HAR" and pool[p["id"]]["ask"] == p["ask"]
               for p in ours)
    assert any(i.startswith("U2-") for i in pool)  # undrafted prospects
    with pytest.raises(ValueError):
        free_agency.sign("nobody", "HAR")


def test_sign_in_the_game(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DEFAULT_DB_FILE", scratch_db)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    client = TestClient(app)
    assert client.post("/api/saves/new", json={"name": "fa", "seed": 3}).status_code == 200
    view = client.get("/api/hub/free-agents").json()
    signable = next(a for a in view["players"] if not a["problems"])
    r = client.post("/api/hub/free-agents/sign", json={"player_id": signable["id"]})
    assert r.status_code == 200 and r.json()["signed_by"] == "HAR"
    assert client.post("/api/hub/free-agents/sign", json={"player_id": signable["id"]}).status_code == 400
    assert client.get("/api/hub/free-agents").json()["roster"] == view["roster"] + 1
