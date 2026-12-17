"""Checks for season goals (task 7.5) and naming the team (task 7.6). No API key needed."""

import pytest

from agents import goals, history, league_db, offseason, playoffs, saves, season
from tests.test_offseason import finish_season


def test_goals_are_picked_before_week_1_and_then_lock(scratch_db):
    assert goals.view()["status"] == [] and not goals.locked()
    with pytest.raises(ValueError, match="Pick up to 3"):
        goals.choose(["win_7", "playoffs", "champions", "cap_5"])
    with pytest.raises(ValueError, match="Unknown goal"):
        goals.choose(["win_20"])
    goals.choose(["win_7", "home_unbeaten"])
    assert goals.chosen() == ["win_7", "home_unbeaten"]
    assert [g["state"] for g in goals.status()] == ["open", "open"]

    game = season.games(1)[0]
    season.record_result(game["id"], 24, 17)
    assert goals.locked()
    with pytest.raises(ValueError, match="lock"):
        goals.choose(["champions"])


def test_every_goal_is_settled_by_the_end_and_kept_in_the_history(scratch_db):
    goals.choose(["win_7", "home_unbeaten", "title_no_trades"])
    finish_season()  # the home team always wins 24-17
    wins = next(r for r in season.standings() if r["team_id"] == "HAR")["wins"]
    by_id = {g["id"]: g for g in goals.status()}
    assert by_id["win_7"]["state"] == ("met" if wins >= 7 else "missed")
    assert by_id["home_unbeaten"]["state"] == "met"
    champs = playoffs.bracket()["champion"]["team_id"] == "HAR"
    assert by_id["title_no_trades"]["state"] == ("met" if champs else "missed")
    assert playoffs.summary()["goals"] == goals.status()

    offseason.next_season()
    assert goals.chosen() == [] and not goals.locked()  # a new season, new goals
    kept = history.history()
    assert [g["id"] for g in kept["seasons"][0]["goals"]] == ["win_7", "home_unbeaten", "title_no_trades"]
    assert kept["all_time"]["goals_set"] == 3


def test_a_new_game_can_rename_the_team(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    path = saves.new_game("ospreys", season_seed=1, city="  Port  Royal ", nickname="Ospreys")
    assert league_db.our_name(path) == ("Port Royal", "Ospreys")
    assert {t["id"] for t in league_db.load_league(path)["teams"]} >= {"HAR"}  # the id stays
    assert league_db.named(["GM of the Harbor City Herons; 'we' means the Herons."], path) == \
        ["GM of the Port Royal Ospreys; 'we' means the Ospreys."]

    with pytest.raises(ValueError, match="already in the league"):
        saves.new_game("clash", city="Somewhere", nickname="coyotes")
    with pytest.raises(ValueError, match="both"):
        saves.new_game("half", city="Somewhere")
    assert not (tmp_path / "saves" / "clash.db").exists() and not (tmp_path / "saves" / "half.db").exists()
