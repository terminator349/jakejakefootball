"""Season goals (task 7.5): up to three targets the owner sets at week 1.

Plain Python, read from the save like the achievements (agents/achievements.py, whose
checks several goals reuse). The owner's pick is kept in `settings` under "goals" until
the offseason, when the season summary keeps each goal's result (agents/offseason.py)
and the next season starts with none. Goals lock once week 1 is played.

Each chosen goal is "met", "missed" or "open" (can still go either way).
"""

import json
from pathlib import Path

from agents import achievements, season
from agents.league_db import connect, load_league, setting

OUR_TEAM = "HAR"
MOST = 3

# (id, tier, title), in the order the screen shows them.
GOALS = [
    ("win_7", "Easy", "Win 7 games"),
    ("cap_5", "Easy", "Finish with $5M of cap space or more"),
    ("called_win", "Easy", "Win a game you called"),
    ("winning_record", "Normal", "Finish with a winning record"),
    ("playoffs", "Normal", "Make the playoffs"),
    ("beat_every_rival", "Normal", "Beat every rival at least once"),
    ("win_12", "Hard", "Win 12 games"),
    ("best_point_diff", "Hard", "Have the league's best point difference"),
    ("champions", "Hard", "Win the championship"),
    ("home_unbeaten", "Legendary", "Win every home game"),
    ("title_no_trades", "Legendary", "Win the championship without making a trade"),
    ("fewest_allowed_title", "Legendary", "Allow the fewest points in the league and win the championship"),
]
TITLES = {g[0]: g[2] for g in GOALS}


def chosen(db_file: Path | None = None) -> list[str]:
    db = connect(db_file)
    try:
        return setting(db, "goals", [])
    finally:
        db.close()


def locked(db_file: Path | None = None) -> bool:
    """Goals can be changed only before week 1 is played (a game being called counts)."""
    db = connect(db_file)
    try:
        week, = db.execute("SELECT current_week FROM game").fetchone()
        played = db.execute("SELECT COUNT(*) FROM games WHERE week = 1 AND home_score IS NOT NULL").fetchone()[0]
        live = db.execute("SELECT COUNT(*) FROM live_games").fetchone()[0]
    finally:
        db.close()
    return week != 1 or played > 0 or live > 0


def choose(ids: list[str], db_file: Path | None = None) -> list[str]:
    """Set this season's goals. Raises ValueError if they're locked or not valid."""
    if locked(db_file):
        raise ValueError("Goals lock once week 1 is played: set them at the start of next season.")
    if unknown := [i for i in ids if i not in TITLES]:
        raise ValueError(f"Unknown goal {unknown[0]!r}.")
    if len(set(ids)) != len(ids) or len(ids) > MOST:
        raise ValueError(f"Pick up to {MOST} different goals.")
    db = connect(db_file)
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('goals', ?)", (json.dumps(ids),))
    finally:
        db.close()
    return ids


def clear(db) -> None:
    """The next season starts with no goals (called inside the offseason's transaction)."""
    db.execute("DELETE FROM settings WHERE key = 'goals'")


def _home_games(db_file: Path | None) -> list[tuple[int, int]]:
    db = connect(db_file)
    try:
        return [(r[0], r[1]) for r in db.execute(
            "SELECT home_score, away_score FROM games WHERE home_team_id = ? AND home_score IS NOT NULL", (OUR_TEAM,))]
    finally:
        db.close()


def status(db_file: Path | None = None) -> list[dict]:
    """Each chosen goal: met, missed or open, with a few words on where it stands."""
    ids = chosen(db_file)
    if not ids:
        return []
    found = achievements._found(db_file)
    table = season.standings(db_file)
    us = next(r for r in table if r["team_id"] == OUR_TEAM)
    others = [r for r in table if r["team_id"] != OUR_TEAM]
    reg_over, over = season.regular_season_over(db_file), season.season_over(db_file)
    league = load_league(db_file)
    space = league["rules"]["salary_cap"] - sum(p["salary"] for p in league["players"] if p["team_id"] == OUR_TEAM)
    title = "champions" in found
    no_title = not title and (over or (reg_over and "playoffs" not in found))
    record = f"{us['wins']}-{us['losses']}" + (f"-{us['ties']}" if us["ties"] else "")
    best_diff = us["point_diff"] >= max(r["point_diff"] for r in others)
    fewest = us["points_against"] <= min(r["points_against"] for r in others)
    home_lost = any(h <= a for h, a in _home_games(db_file))

    def state(met: bool, missed: bool) -> str:
        return "met" if met else "missed" if missed else "open"

    def wins(n: int) -> tuple[str, str]:
        return state(us["wins"] >= n, reg_over), f"{us['wins']} wins"

    checks = {
        "win_7": lambda: wins(7),
        "win_12": lambda: wins(12),
        "cap_5": lambda: (state(over and space >= 5, over and space < 5), f"${space:.1f}M of cap space"),
        "called_win": lambda: (state("your_call" in found, over), found.get("your_call", "not yet")),
        "winning_record": lambda: (state(reg_over and us["wins"] > us["losses"],
                                         reg_over and us["wins"] <= us["losses"]), record),
        "playoffs": lambda: (state("playoffs" in found, reg_over and "playoffs" not in found), record),
        "beat_every_rival": lambda: (state("beat_them_all" in found, over), found.get("beat_them_all", "not yet")),
        "best_point_diff": lambda: (state(reg_over and best_diff, reg_over and not best_diff),
                                    f"{us['point_diff']:+d} point difference"),
        "champions": lambda: (state(title, no_title), found.get("champions", "not yet")),
        "home_unbeaten": lambda: (state(over and not home_lost, home_lost),
                                  "lost at home" if home_lost else "unbeaten at home"),
        "title_no_trades": lambda: (state(title and "first_trade" not in found, no_title or "first_trade" in found),
                                    f"traded in {found['first_trade']}" if "first_trade" in found else "no trades"),
        "fewest_allowed_title": lambda: (state(title and reg_over and fewest,
                                               no_title or (reg_over and not fewest)),
                                         f"{us['points_against']} points allowed"),
    }
    tiers = {g[0]: g[1] for g in GOALS}
    out = []
    for i in ids:
        st, detail = checks[i]()
        out.append({"id": i, "tier": tiers[i], "title": TITLES[i], "state": st, "detail": detail})
    return out


def view(db_file: Path | None = None) -> dict:
    """What the week screen shows: every goal to pick from, the chosen ones and where they stand."""
    picked = chosen(db_file)
    return {"all": [{"id": i, "tier": t, "title": title, "chosen": i in picked} for i, t, title in GOALS],
            "status": status(db_file), "locked": locked(db_file), "most": MOST}
