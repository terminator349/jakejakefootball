"""Free agents (task 7.2): players no team has under contract, that any team may sign.

Plain Python, like the trade rules. The pool (`free_agents`) starts each game with a
couple of veterans at every position, and each offseason (agents/offseason.py) fills it
with the players whose contracts ran out and nobody kept, and the prospects nobody
drafted. A free agent signs at his asking price for his asking length, only if his new
team stays at or under the roster maximum and under the hard cap. Unsigned players are
gone at the next offseason.

The owner signs from the Free agents tab. Between weeks of the regular season each rival
signs at most one: the best free agent who would start for it and fits.

A signed player keeps his row here (`signed_by`, `signed_week`): it's the record the news
and the league's player check read.
"""

import json
import random
from pathlib import Path

from agents import season
from agents.league_db import connect, load_league
from data.generate_league import POSITION_RATINGS, clamp, unique_name

OUR_TEAM = "HAR"
STARTING_POOL = 2   # free agents at each position in a new game, before any contract has run out


def _row(p: dict, ask: float, years: int, last_team: str | None) -> tuple:
    return (p["id"], p["name"], p["position"], p["age"], p["overall"], json.dumps(p["ratings"]), ask, years,
            last_team)


def add(db, players: list[dict]) -> None:
    """Put players in the pool. Each needs id, name, position, age, overall, ratings, ask,
    years and (if he had one) last_team_id."""
    db.executemany("INSERT INTO free_agents (id, name, position, age, overall, ratings, ask, years, last_team_id) "
                   "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   [_row(p, p["ask"], p["years"], p.get("last_team_id")) for p in players])


def starting_pool(players: list[dict], season_seed: int) -> list[dict]:
    """The free agents a new game starts with: veterans good enough to start for a thin team."""
    from agents.trade_desk import _valuation  # trade_desk reads the league; this runs while it's built
    rng, k = random.Random(f"{season_seed}-free-agents"), _valuation().curves(players)
    used, pool = {p["name"] for p in players}, []
    for position, keys in POSITION_RATINGS.items():
        for _ in range(STARTING_POOL):
            base = rng.gauss(64, 5)
            ratings = {key: clamp(base + rng.gauss(0, 4)) for key in keys}
            overall = round(sum(ratings.values()) / len(ratings))
            pool.append({"id": f"FA-{len(pool) + 1:02d}", "name": unique_name(rng, used), "position": position,
                         "age": rng.randint(25, 33), "overall": overall, "ratings": ratings,
                         "ask": max(1.0, _valuation().market_value(position, overall, k)),
                         "years": rng.randint(1, 2)})
    return pool


def available(db_file: Path | None = None) -> list[dict]:
    """The free agents still unsigned, best first."""
    db = connect(db_file)
    try:
        rows = db.execute("SELECT * FROM free_agents WHERE signed_by IS NULL ORDER BY overall DESC, id").fetchall()
    finally:
        db.close()
    return [{**dict(r), "ratings": json.loads(r["ratings"])} for r in rows]


def signed_ids(db_file: Path | None = None) -> set[str]:
    db = connect(db_file)
    try:
        return {r[0] for r in db.execute("SELECT id FROM free_agents WHERE signed_by IS NOT NULL")}
    finally:
        db.close()


def _weakest_starter(league: dict, team: str, position: str) -> int:
    """The overall of the team's last starter at a position (0 if it hasn't enough players)."""
    n = league["rules"]["starters_per_position"][position]
    depth = sorted((p["overall"] for p in league["players"] if p["team_id"] == team and p["position"] == position),
                   reverse=True)
    return depth[n - 1] if len(depth) >= n else 0


def problems(league: dict, team: str, agent: dict) -> list[str]:
    """Why a team can't sign this free agent: none, if it can."""
    roster = [p for p in league["players"] if p["team_id"] == team]
    payroll, cap, most = sum(p["salary"] for p in roster), league["rules"]["salary_cap"], league["rules"]["roster_max"]
    out = []
    if len(roster) + 1 > most:
        out.append(f"The roster is full ({len(roster)} of {most}).")
    if payroll + agent["ask"] > cap:
        out.append(f"His ${agent['ask']:.2f}M would put the payroll at ${payroll + agent['ask']:.2f}M, "
                   f"over the ${cap:.0f}M hard cap.")
    return out


def sign(player_id: str, team: str, db_file: Path | None = None) -> dict:
    """Sign a free agent to a team at his asking price. Raises ValueError if the rules refuse."""
    if season.season_over(db_file):
        raise ValueError("The season is over: free agents sign again once the next one starts.")
    agent = next((a for a in available(db_file) if a["id"] == player_id), None)
    if agent is None:
        raise ValueError(f"{player_id} isn't an unsigned free agent.")
    league = load_league(db_file)
    if team not in {t["id"] for t in league["teams"]}:
        raise ValueError(f"Unknown team {team!r}.")
    if refused := problems(league, team, agent):
        raise ValueError(f"{agent['name']} can't sign: " + " ".join(refused))
    db = connect(db_file)
    try:
        with db:
            week = db.execute("SELECT current_week FROM game").fetchone()[0]
            db.execute("INSERT INTO players VALUES (?, ?, ?, ?, ?, ?, 0)",
                       (agent["id"], team, agent["name"], agent["position"], agent["age"], agent["overall"]))
            db.executemany("INSERT INTO ratings VALUES (?, ?, ?)",
                           [(agent["id"], k, v) for k, v in agent["ratings"].items()])
            db.execute("INSERT INTO contracts VALUES (?, ?, ?)", (agent["id"], agent["ask"], agent["years"]))
            db.execute("UPDATE free_agents SET signed_by = ?, signed_week = ? WHERE id = ?", (team, week, agent["id"]))
    finally:
        db.close()
    return {**agent, "signed_by": team, "signed_week": week}


def view(db_file: Path | None = None) -> dict:
    """The pool as the owner sees it: each free agent, whether he'd start for us, and
    whether we can sign him now."""
    league = load_league(db_file)
    ours = [p for p in league["players"] if p["team_id"] == OUR_TEAM]
    payroll = round(sum(p["salary"] for p in ours), 2)
    return {"roster": len(ours), "roster_max": league["rules"]["roster_max"], "payroll": payroll,
            "cap": league["rules"]["salary_cap"], "open": not season.season_over(db_file),
            "players": [{**a, "would_start": a["overall"] > _weakest_starter(league, OUR_TEAM, a["position"]),
                         "problems": problems(league, OUR_TEAM, a)} for a in available(db_file)]}


def _team_name(league: dict, team: str) -> str:
    t = next(t for t in league["teams"] if t["id"] == team)
    return f"{t['city']} {t['name']}"


def between_weeks(db_file: Path | None = None) -> list[str]:
    """Each rival signs the best free agent who would start for it and fits, if there is one:
    at most one a team a week, in the regular season. Returns the news."""
    if season.regular_season_over(db_file):
        return []
    news = []
    for team in [t["id"] for t in load_league(db_file)["teams"] if t["id"] != OUR_TEAM]:
        league = load_league(db_file)
        for agent in available(db_file):
            if agent["overall"] > _weakest_starter(league, team, agent["position"]) \
                    and not problems(league, team, agent):
                sign(agent["id"], team, db_file)
                news.append(f"{_team_name(league, team)} signed free agent {agent['name']} ({agent['position']}, "
                            f"{agent['overall']}) for ${agent['ask']:.1f}M.")
                break
    return news


def news(week: int, db_file: Path | None = None) -> list[str]:
    """Other teams' signings this week, for the week screen."""
    league = load_league(db_file)
    db = connect(db_file)
    try:
        rows = db.execute("SELECT * FROM free_agents WHERE signed_week = ? AND signed_by != ? ORDER BY rowid",
                          (week, OUR_TEAM)).fetchall()
    finally:
        db.close()
    return [f"{_team_name(league, r['signed_by'])} signed free agent {r['name']} ({r['position']}, {r['overall']}) "
            f"for ${r['ask']:.1f}M." for r in rows]
