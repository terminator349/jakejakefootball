"""Checks for achievements (task 6.3). No API key needed."""

from agents import achievements, rivals, season


def our_first_game(db_file):
    return next(g for g in season.games(1, db_file) if "HAR" in (g["home_team_id"], g["away_team_id"]))


def test_a_new_save_has_earned_nothing(scratch_db):
    out = achievements.check(scratch_db)
    assert out["earned"] == 0 and out["total"] == len(achievements.ACHIEVEMENTS) and out["new"] == []
    assert all(a["week"] is None for a in out["all"])


def test_a_big_shutout_win_earns_three_once(scratch_db):
    g = our_first_game(scratch_db)
    home = g["home_team_id"] == "HAR"
    season.record_result(g["id"], 28 if home else 0, 0 if home else 28, db_file=scratch_db)
    out = achievements.check(scratch_db)
    assert set(out["new"]) == {"On the board", "Shutout", "Statement win"}
    earned = {a["id"]: a for a in out["all"] if a["week"]}
    assert earned["first_win"]["detail"].startswith("28-0 against")
    again = achievements.check(scratch_db)
    assert again["new"] == [] and again["earned"] == 3


def test_a_rival_that_likes_us_counts(scratch_db):
    rivals.remember("MES", "trade", "We made a trade.", None, scratch_db)
    out = achievements.check(scratch_db)
    assert out["new"] == ["Good terms"]
