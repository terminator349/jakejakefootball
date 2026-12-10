"""Achievements (task 6.3): milestones the owner earns during a season.

Plain Python, read from the save: the games, the plays, the called games, the
trades and the rivals' memory. `check()` runs whenever the owner looks at the week
(the hub), keeps any newly earned achievement with the week it was earned, and
returns the new ones so the page can announce them. Once earned, an achievement
stays earned, even if what earned it later changes (a record that slips back).
"""

from pathlib import Path

from agents import playoffs, rivals, rules
from agents.league_db import connect, load_league

OUR_TEAM = "HAR"
COMEBACK = 10   # points we trailed by, at some point, in a game we won
STATEMENT = 21  # a win by at least this much

# (id, title, how to earn it), in the order the screen shows them.
ACHIEVEMENTS = [
    ("first_win", "On the board", "Win a game."),
    ("your_call", "Your call", "Win a game you called yourself."),
    ("every_snap", "Every snap", "Call every snap of a game, and win it."),
    ("shutout", "Shutout", "Hold a team to zero points."),
    ("statement", "Statement win", f"Win by {STATEMENT} or more."),
    ("comeback", "Comeback", f"Win a game after trailing by {COMEBACK} or more."),
    ("first_trade", "Open for business", "Make a trade."),
    ("haggler", "Haggler", "Close a trade after countering a rival back."),
    ("good_terms", "Good terms", "Get a rival front office to like you."),
    ("beat_them_all", "Beat them all", "Beat every rival at least once in a season."),
    ("winning_season", "Winning season", "Finish the regular season with more wins than losses."),
    ("playoffs", "Playoff team", "Make the playoffs."),
    ("champions", "Champions", "Win the championship."),
]
TITLES = {a[0]: a[1] for a in ACHIEVEMENTS}


def _our_games(db) -> list[dict]:
    out = []
    for g in db.execute("SELECT id, week, home_team_id, away_team_id, home_score, away_score FROM games "
                        "WHERE home_score IS NOT NULL AND ? IN (home_team_id, away_team_id) ORDER BY week",
                        (OUR_TEAM,)):
        home = g["home_team_id"] == OUR_TEAM
        us, them = (g["home_score"], g["away_score"]) if home else (g["away_score"], g["home_score"])
        worst = db.execute(f"SELECT MIN({'home_score - away_score' if home else 'away_score - home_score'}) "
                           "FROM plays WHERE game_id = ?", (g["id"],)).fetchone()[0]
        out.append({"id": g["id"], "week": g["week"], "opponent": g["away_team_id"] if home else g["home_team_id"],
                    "us": us, "them": them, "won": us > them, "worst": min(0, worst or 0)})
    return out


def _found(db_file: Path | None) -> dict[str, str]:
    """Every achievement the save shows right now, with a few words on how."""
    db = connect(db_file)
    try:
        games = _our_games(db)
        called = {r["game_id"]: r["level"] for r in db.execute(
            "SELECT game_id, level FROM live_games WHERE team_id = ?", (OUR_TEAM,))}
        week, = db.execute("SELECT current_week FROM game").fetchone()
        accepted = [r["id"] for r in db.execute(
            "SELECT id FROM trade_proposals WHERE status = 'accepted' AND ? IN (from_team_id, to_team_id)",
            (OUR_TEAM,))]
    finally:
        db.close()
    league = load_league(db_file)
    names = {t["id"]: f"{t['city']} {t['name']}" for t in league["teams"]}
    found = {}

    def score(g):
        return f"{g['us']}-{g['them']} against {names[g['opponent']]} in week {g['week']}"

    wins = [g for g in games if g["won"]]
    if wins:
        found["first_win"] = score(wins[0])
    if g := next((g for g in wins if g["id"] in called), None):
        found["your_call"] = score(g)
    if g := next((g for g in wins if called.get(g["id"]) == "every"), None):
        found["every_snap"] = score(g)
    if g := next((g for g in games if g["them"] == 0), None):
        found["shutout"] = score(g)
    if g := next((g for g in wins if g["us"] - g["them"] >= STATEMENT), None):
        found["statement"] = score(g)
    if g := next((g for g in wins if g["worst"] <= -COMEBACK), None):
        found["comeback"] = f"down {-g['worst']}, won {score(g)}"
    trades = [m for m in rules.move_log(db_file)
              if OUR_TEAM in {p["from_team_id"] for p in m["players"]} | {p["to_team_id"] for p in m["players"]}]
    if trades:
        found["first_trade"] = f"week {trades[0]['week']}"
    if haggled := [pid for pid in accepted if rivals.rounds(pid, db_file) >= 2]:
        found["haggler"] = f"offer #{haggled[0]}"
    warm = [t for t in names if t != OUR_TEAM and rivals.relationship(t, db_file)["mood"] == "warm"]
    if warm:
        found["good_terms"] = names[warm[0]]
    rivals_beaten = {g["opponent"] for g in wins}
    if rivals_beaten >= set(names) - {OUR_TEAM}:
        found["beat_them_all"] = f"all {len(rivals_beaten)} by week {max(g['week'] for g in wins)}"
    season_games = league["rules"]["season_games"]
    if week > season_games:
        regular = [g for g in games if g["week"] <= season_games]
        w, losses = sum(g["won"] for g in regular), sum(g["us"] < g["them"] for g in regular)
        if w > losses:
            found["winning_season"] = f"{w}-{losses}"
    if (b := playoffs.bracket(db_file)) and b["we_made_it"]:
        found["playoffs"] = "made the bracket"
        if b["champion"] and b["champion"]["team_id"] == OUR_TEAM:
            found["champions"] = "won the final"
    return found


def check(db_file: Path | None = None) -> dict:
    """Keep any achievement newly earned, at this week. Returns every achievement, earned
    or not, and the ids earned just now."""
    found = _found(db_file)
    db = connect(db_file)
    try:
        with db:
            week, = db.execute("SELECT current_week FROM game").fetchone()
            kept = {r["id"] for r in db.execute("SELECT id FROM achievements")}
            new = [a for a in found if a not in kept]
            db.executemany("INSERT INTO achievements (id, week, detail) VALUES (?, ?, ?)",
                           [(a, week, found[a]) for a in new])
            rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM achievements")}
    finally:
        db.close()
    return {"all": [{"id": a, "title": title, "how": how, "week": rows.get(a, {}).get("week"),
                     "detail": rows.get(a, {}).get("detail")} for a, title, how in ACHIEVEMENTS],
            "earned": len(rows), "total": len(ACHIEVEMENTS), "new": [TITLES[a] for a in new]}
