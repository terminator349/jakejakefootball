"""Checks for the GM benchmark (task 6.2). No API key needed."""

import pytest
from starlette.testclient import TestClient

from agents import benchmark, league_db, saves
from agents.benchmark import Season


def season(seed, take_gm, wins, pf=300, pa=300, playoffs="missed the playoffs", trades=0):
    return Season(seed, take_gm, wins, 17 - wins, 0, pf, pa, 3, playoffs, trades, 2.0)


def test_compare_lines_up_the_two_owners_on_the_same_seeds():
    with_gm = [season(1, True, 10, 350, 300, "won the championship", 3), season(2, True, 7, trades=1)]
    alone = [season(1, False, 8, 310, 320), season(2, False, 9)]
    out = benchmark.compare(with_gm, alone)
    assert out["with_gm"]["wins"] == 8.5 and out["alone"]["wins"] == 8.5 and out["wins_gained"] == 0
    assert (out["seasons_better"], out["seasons_worse"]) == (1, 1)
    assert out["with_gm"]["titles"] == 1 and out["with_gm"]["playoffs"] == 0.5 and out["alone"]["playoffs"] == 0
    assert out["with_gm"]["point_difference"] == 25.0 and out["with_gm"]["trades"] == 2


def test_a_season_knows_how_far_we_went():
    assert season(1, True, 9, playoffs="won the championship").champion
    assert season(1, True, 9, playoffs="lost in the final to Summit").made_playoffs
    assert not season(1, True, 5).made_playoffs


@pytest.fixture
def client(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DEFAULT_DB_FILE", scratch_db)
    monkeypatch.setattr(league_db, "DB_FILE", league_db.DB_FILE)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return TestClient(app)


def test_the_owner_who_ignores_the_gm_never_trades(client):
    owner = benchmark.BenchmarkOwner(client, take_gm=False)
    result = owner.season(3)
    assert result.trades == 0 and result.wins + result.losses + result.ties == 17
    assert not any(e[0] in ("worked the deadline", "accepted offer") for e in owner.log)
