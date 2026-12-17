"""Franchise history (task 7.3): every finished season in the save, and records across them.

Plain Python over the `seasons` table (6.5), which keeps each season's summary (G6) when
the offseason runs. The season being played isn't in it until then.
"""

import json
from pathlib import Path

from agents.league_db import connect

CHAMPIONS = "won the championship"


def _wins_losses(record: str) -> tuple[int, int, int]:
    w, l, *t = (int(x) for x in record.split("-"))
    return w, l, t[0] if t else 0


def history(db_file: Path | None = None) -> dict:
    """Each finished season, oldest first, with the best one, the titles and the all-time
    records. Every season's line is its kept summary, so it reads as it did at the time."""
    db = connect(db_file)
    try:
        rows = db.execute("SELECT season, summary FROM seasons ORDER BY season").fetchall()
    finally:
        db.close()
    seasons = []
    for r in rows:
        s = json.loads(r["summary"])
        w, l, t = _wins_losses(s["record"])
        seasons.append({"season": r["season"], "record": s["record"], "wins": w, "losses": l, "ties": t,
                        "standing": s["standing"], "points_for": s["points_for"],
                        "points_against": s["points_against"], "playoffs": s["playoffs"] or "missed the playoffs",
                        "trades": s["trades"], "leaders": s["leaders"],
                        "goals": s.get("goals", [])})  # 7.5; a season from before it had none
    if not seasons:
        return {"seasons": [], "best": None, "titles": [], "all_time": None}

    best = max(seasons, key=lambda s: (s["playoffs"] == CHAMPIONS, s["wins"], s["points_for"] - s["points_against"]))
    marks = {}  # each leader stat's best single season
    for s in seasons:
        for x in s["leaders"]:
            if x["stat"] not in marks or x["total"] > marks[x["stat"]]["total"]:
                marks[x["stat"]] = {**x, "season": s["season"]}
    wins, losses, ties = (sum(s[k] for s in seasons) for k in ("wins", "losses", "ties"))
    return {
        "seasons": seasons,
        "best": best["season"],
        "titles": [s["season"] for s in seasons if s["playoffs"] == CHAMPIONS],
        "all_time": {
            "record": f"{wins}-{losses}" + (f"-{ties}" if ties else ""),
            "playoffs": sum(s["playoffs"] != "missed the playoffs" for s in seasons),
            "trades": sum(len(s["trades"]) for s in seasons),
            "goals_met": sum(g["state"] == "met" for s in seasons for g in s["goals"]),
            "goals_set": sum(len(s["goals"]) for s in seasons),
            "most_points": max(seasons, key=lambda s: s["points_for"])["season"],
            "fewest_allowed": min(seasons, key=lambda s: s["points_against"])["season"],
            "leaders": list(marks.values()),
        },
    }
