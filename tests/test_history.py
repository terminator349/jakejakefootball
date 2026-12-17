"""Checks for the franchise history (task 7.3). No API key needed.

Finished seasons are written straight into the `seasons` table, as the offseason keeps
them, so these don't depend on the offseason itself.
"""

import json

from agents import history, playoffs
from agents.league_db import connect
from tests.test_offseason import finish_season


def keep(season: int, summary: dict) -> None:
    db = connect()
    with db:
        db.execute("INSERT INTO seasons VALUES (?, 1, ?, '[]', '{}')", (season, json.dumps(summary)))
    db.close()


def test_no_history_before_the_first_offseason(scratch_db):
    assert history.history() == {"seasons": [], "best": None, "titles": [], "all_time": None}


def test_history_keeps_each_season_and_adds_them_up(scratch_db):
    finish_season()
    first = {**playoffs.summary(), "leaders": [{"stat": "sacks", "name": "A", "position": "DE", "total": 9},
                                               {"stat": "interceptions", "name": "B", "position": "CB", "total": 5}]}
    second = {**first, "record": "13-4", "points_for": first["points_for"] + 1, "points_against": 1,
              "playoffs": "won the championship", "trades": ["Week 3: a trade"],
              "leaders": [{"stat": "sacks", "name": "C", "position": "DT", "total": 12},
                          {"stat": "interceptions", "name": "B", "position": "CB", "total": 3}]}
    keep(1, first)
    keep(2, second)

    h = history.history()
    assert [s["season"] for s in h["seasons"]] == [1, 2]
    one = h["seasons"][0]
    assert one["record"] == first["record"] and one["standing"] == first["standing"]
    assert one["trades"] == first["trades"] and one["leaders"] == first["leaders"]
    assert one["wins"] + one["losses"] + one["ties"] == 17
    assert h["best"] == 2 and h["titles"] == [2]
    a = h["all_time"]
    assert a["record"].startswith(f"{one['wins'] + 13}-{one['losses'] + 4}")
    assert a["trades"] == len(first["trades"]) + 1
    assert a["most_points"] == 2 and a["fewest_allowed"] == 2
    assert a["playoffs"] == 1 + (one["playoffs"] != "missed the playoffs")
    best_marks = {m["stat"]: (m["name"], m["season"]) for m in a["leaders"]}
    assert best_marks == {"sacks": ("C", 2), "interceptions": ("B", 1)}  # each stat's best single season


def test_the_record_parses_ties():
    assert history._wins_losses("9-7-1") == (9, 7, 1) and history._wins_losses("12-5") == (12, 5, 0)
