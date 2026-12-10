"""Checks for playing on into the next season (task 6.5). No API key needed.

The season is filled in with record_result (the home team wins 24-17), playoffs
included, so the tests are quick.
"""

import json

import pytest
from starlette.testclient import TestClient

from agents import league_db, memory, offseason, rivals, saves, season
from agents.league_db import connect, load_league


def finish_season() -> None:
    while not season.season_over():
        for game in season.games(season.current_week()):
            if game["home_score"] is None:
                season.record_result(game["id"], 24, 17)
        season.advance_week()


def check_rosters(league: dict) -> None:
    r = league["rules"]
    for team in league["teams"]:
        roster = [p for p in league["players"] if p["team_id"] == team["id"]]
        assert r["roster_min"] <= len(roster) <= r["roster_max"], team["id"]
        assert sum(p["salary"] for p in roster) <= r["salary_cap"], team["id"]


def test_the_season_must_be_over_first(scratch_db):
    with pytest.raises(ValueError, match="isn't over"):
        offseason.next_season()


@pytest.mark.parametrize("kind", ["generated", "real"])
def test_the_offseason_ages_expires_drafts_and_starts_week_1(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(league_db, "DB_FILE", tmp_path / "league.db")
    league_db.build(league=kind)
    before = {p["id"]: p for p in load_league()["players"]}
    finish_season()
    report = offseason.next_season()

    after = load_league()
    check_rosters(after)
    assert all(len([p for p in after["players"] if p["team_id"] == t["id"]]) == offseason.ROSTER_TARGET
               for t in after["teams"])
    assert season.current_week() == 1 and not season.season_over() and offseason.season_number() == 2
    assert len(season.games()) == 3 * after["rules"]["season_games"]  # a new schedule, nothing played
    assert all(g["home_score"] is None for g in season.games())
    assert all(p["contract_years"] >= 1 for p in after["players"])
    stayed = [p for p in after["players"] if p["id"] in before]
    rookies = [p for p in after["players"] if p["id"] not in before]
    assert all(p["age"] == before[p["id"]]["age"] + 1 for p in stayed)
    assert rookies and all(p["age"] <= 24 and p["contract_years"] == 3 for p in rookies)
    gone = set(before) - {p["id"] for p in after["players"]}
    assert all(before[i]["contract_years"] == 1 for i in gone)  # only expiring contracts leave
    assert report["season"] == 2 and report["drafted"]
    names = [p["name"] for p in after["players"]]
    assert len(names) == len(set(names))


def test_the_same_save_has_the_same_offseason(tmp_path, monkeypatch):
    reports = []
    for name in ("a", "b"):
        monkeypatch.setattr(league_db, "DB_FILE", tmp_path / f"{name}.db")
        league_db.build(season_seed=7)
        finish_season()
        reports.append(offseason.next_season())
    assert reports[0] == reports[1]


def test_memory_and_grudges_carry_into_the_next_season(scratch_db):
    db = connect()
    with db:
        db.execute("INSERT INTO orders (week, text, terms) VALUES (2, 'Upgrade safety', '{}')")
        db.execute("INSERT INTO gm_proposals (order_id, week, team_id, sends, receives, reason, status, owner_note, "
                   "decided_week) VALUES (1, 2, 'MES', '[\"HAR-01\"]', '[\"MES-01\"]', 'why not', 'vetoed', "
                   "'Not our QB', 2)")
    db.close()
    rivals.remember("LAK", "lowball", "They lowballed us.", None, scratch_db)
    finish_season()
    offseason.next_season()

    entries = memory.timeline()
    assert [e["kind"] for e in entries] == ["vetoed"]  # the decision is kept; the order itself isn't
    assert entries[0]["week"] == 0 and entries[0]["when"] == "Season 1, week 2"
    assert "Season 1, week 2: You vetoed" in memory.text(entries)
    assert memory.since_last_week(1) == []  # last season isn't "since last week"
    assert rivals.relationship("LAK")["goodwill"] == -1.0


def test_play_next_season_in_the_game(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DEFAULT_DB_FILE", scratch_db)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    client = TestClient(app)
    assert client.post("/api/saves/new", json={"name": "two", "seed": 3}).status_code == 200
    assert client.post("/api/hub/next-season", json={}).status_code == 400  # not over yet
    finish_season()
    assert client.get("/api/hub/offseason").json()["season"] == 2  # 7.1: what the owner decides on
    r = client.post("/api/hub/next-season", json={})
    assert r.status_code == 200 and r.json()["season"] == 2
    hub = client.get("/api/hub").json()
    assert hub["season_number"] == 2 and hub["week"] == 1 and hub["offseason"]["season"] == 2
    db = connect()
    assert json.loads(db.execute("SELECT summary FROM seasons").fetchone()[0])["record"]
    db.close()


def test_a_third_season(scratch_db):
    for _ in range(2):
        finish_season()
        offseason.next_season()
    assert offseason.season_number() == 3 and season.current_week() == 1
    check_rosters(load_league())


# ---- 7.1: the owner's offseason calls ------------------------------------------------------

def test_the_preview_is_what_the_offseason_offers(scratch_db):
    finish_season()
    plan = offseason.preview()
    assert plan == offseason.preview()  # the same every time for a save
    assert plan["expiring"] and plan["prospects"] and plan["gm_board"]
    assert all(p["ask"] >= 1.0 and 1 <= p["years"] <= 3 for p in plan["expiring"])
    keep = [p["id"] for p in plan["expiring"] if p["gm"]]
    report = offseason.next_season(re_sign=keep)
    ours = {p["id"]: p for p in load_league()["players"] if p["team_id"] == "HAR"}
    assert all(i in ours for i in keep) and not any(p["id"] in ours for p in plan["expiring"] if not p["gm"])
    assert len(report["re_signed"]) == len(keep)
    kept = next(p for p in plan["expiring"] if p["gm"])
    assert ours[kept["id"]]["salary"] == kept["ask"] and ours[kept["id"]]["contract_years"] == kept["years"]


def test_the_owner_can_let_everyone_go_and_draft_from_the_board(scratch_db):
    finish_season()
    plan = offseason.preview()
    kickers = [x["id"] for x in plan["prospects"] if x["position"] == "K"]
    offseason.next_season(re_sign=[], board=kickers)
    league = load_league()
    ours = [p for p in league["players"] if p["team_id"] == "HAR"]
    assert not {p["id"] for p in plan["expiring"]} & {p["id"] for p in ours}
    rookies = sorted((p for p in ours if p["id"].startswith("R2-")), key=lambda p: p["id"])
    assert rookies[0]["position"] == "K"  # the board comes first
    check_rosters(league)


def test_the_owner_cant_re_sign_past_the_cap(scratch_db, monkeypatch):
    finish_season()
    plan = offseason.preview()
    monkeypatch.setattr(offseason, "ROOKIE_RESERVE", 100.0)
    with pytest.raises(ValueError, match="no room under the cap"):
        offseason.next_season(re_sign=[plan["expiring"][0]["id"]])
    assert season.season_over()  # nothing changed
