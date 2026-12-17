"""Multiple seasons (task 6.5): the offseason, and on to the next season.

Once the final is played the owner can play on. `next_season()` runs the offseason
in plain Python, seeded by the season seed, so the same save gives the same summer:

    1. The season is kept (the `seasons` table): its summary, and what the front office
       still remembers of it, the owner's decisions and the trades made (agents/memory.py
       reads them back). The rivals' memory of us (6.1) is left as it is: grudges carry.
    2. Everyone is a year older, and ratings move with age: the young improve, the old decline.
    3. Contracts run down a year. A player whose contract is up re-signs at his market
       value (the player-valuation skill's formula) if he's young and good enough and his
       team can pay him and still fill its roster; otherwise he becomes a free agent
       (7.2), with the prospects nobody drafted. Last offseason's unsigned free agents
       are gone.
    4. A rookie draft refills every roster to 48, worst record picking first, each team
       taking the best prospect at its thinnest position on a rookie contract, only while
       the roster stays under the maximum and the payroll under the hard cap.
    5. The cap rolls over: a new league year under the same hard cap, paid from the
       contracts that are left. The games, trades, orders and reports are cleared, and a
       new seed draws a new schedule.

7.1: the owner makes the Herons' calls: `preview()` shows our contracts that are up and
the draft class with the GM's advice, and `next_season(re_sign=..., board=...)` takes the
owner's choices. Without them (the benchmark, old callers) the rules decide for us too.
"""

import copy
import json
import random
from pathlib import Path

from agents import free_agency, goals, memory, playoffs, season
from agents.league_db import connect, load_league
from agents.trade_desk import _valuation
from data.generate_league import POSITION_RATINGS, ROSTER_COUNTS, clamp, unique_name

OUR_TEAM = "HAR"
ROSTER_TARGET = sum(ROSTER_COUNTS.values())  # 48: the draft refills every roster to the size it started at
RESIGN_MAX_AGE = 31      # a player whose contract is up re-signs only at this age or younger...
RESIGN_MIN_OVERALL = 60  # ...and only this good or better
ROOKIE_RESERVE = 3.0     # $M a team keeps free for each open roster spot while it re-signs: the top rookie salary
PROSPECTS_SPARE = 2      # prospects in the pool at each position beyond what the teams need
# The season's own tables, children before parents. The rest (players, rival_memory,
# achievements, seasons, depth_chart) carries on.
SEASON_TABLES = ["live_games", "plays", "player_game_stats", "injuries", "briefings", "game_plans", "gm_answers",
                 "scouting_reports", "gm_proposals", "trade_proposals", "orders", "move_players", "moves", "games"]


def season_number(db_file: Path | None = None) -> int:
    """The season being played: 1 for a new game."""
    db = connect(db_file)
    try:
        return db.execute("SELECT COUNT(*) FROM seasons").fetchone()[0] + 1
    finally:
        db.close()


def last_offseason(db_file: Path | None = None) -> dict | None:
    """The report on the offseason that started this season, or None in the first season."""
    db = connect(db_file)
    try:
        row = db.execute("SELECT offseason FROM seasons ORDER BY season DESC LIMIT 1").fetchone()
        return json.loads(row["offseason"]) if row else None
    finally:
        db.close()


def growth(age: int, rng: random.Random) -> int:
    """How much a player's ratings move over a summer, by his age after it."""
    if age <= 24:
        return rng.randint(0, 4)
    if age <= 28:
        return rng.randint(-1, 2)
    if age <= 31:
        return rng.randint(-2, 1)
    return rng.randint(-4, 0)


def rookie_salary(pick: int) -> float:
    """$M a season: $3M for the first pick, down to the $1M minimum by the 41st."""
    return round(max(1.0, 3.0 - 0.05 * (pick - 1)), 2)


def _develop(players: list[dict], rng: random.Random) -> list[dict]:
    """Everyone a year older, with ratings moved for it. Returns the biggest changes."""
    for p in players:
        p["age"] += 1
        p["change"] = growth(p["age"], rng)
        p["overall"] = clamp(p["overall"] + p["change"])
        p["ratings"] = {k: clamp(v + p["change"]) for k, v in p["ratings"].items()}
    return players


def _decide(roster: list[dict], cap: float, chosen: list[str] | None = None) -> list[dict]:
    """Who on one team re-signs, of those whose contracts are up. By the rules: the best
    first, if young and good enough and the team can still pay a rookie for every open
    spot. By the owner (`chosen`, player ids): those players, if the team can pay them."""
    expiring = sorted((p for p in roster if p["contract_years"] == 0), key=lambda p: -p["overall"])
    kept = [p for p in roster if p["contract_years"] > 0]
    payroll, out = sum(p["salary"] for p in kept), []
    for p in expiring:
        if chosen is not None and p["id"] not in chosen:
            continue
        fits = payroll + p["ask"] + ROOKIE_RESERVE * max(0, ROSTER_TARGET - len(kept) - len(out) - 1) <= cap
        if chosen is not None and not fits:
            raise ValueError(f"Re-signing {p['name']} at ${p['ask']:.1f}M too leaves no room under the cap to fill "
                             f"the roster with rookies (${ROOKIE_RESERVE:.0f}M a spot). Let someone else go.")
        if chosen is not None or (fits and p["age"] <= RESIGN_MAX_AGE and p["overall"] >= RESIGN_MIN_OVERALL):
            payroll += p["ask"]
            out.append(p)
    return out


def _contracts(plan: dict, ours: list[str] | None) -> tuple[list[dict], list[dict]]:
    """Contracts that are up: re-signed at the asking price, or gone. The Herons follow
    `ours` (player ids) if the owner chose, else the rules. Returns who re-signed and who left."""
    cap, players = plan["league"]["rules"]["salary_cap"], plan["players"]
    re_signed = []
    for team in plan["order"]:
        roster = [p for p in players if p["team_id"] == team]
        re_signed += _decide(roster, cap, ours if team == OUR_TEAM else None)
    for p in re_signed:
        p["salary"], p["contract_years"] = p["ask"], p["ask_years"]
    return re_signed, [p for p in players if p["contract_years"] == 0]


def _prospects(needs: dict[str, int], used_names: set, rng: random.Random) -> list[dict]:
    """The draft class: enough prospects at each position for every team's needs, and a few more."""
    pool = []
    for position in POSITION_RATINGS:
        for _ in range(needs.get(position, 0) + PROSPECTS_SPARE):
            base = rng.gauss(60, 6)
            ratings = {k: clamp(base + rng.gauss(0, 5)) for k in POSITION_RATINGS[position]}
            pool.append({"id": f"P-{len(pool) + 1:03d}", "name": unique_name(rng, used_names), "position": position,
                         "age": rng.randint(21, 23), "overall": round(sum(ratings.values()) / len(ratings)),
                         "ratings": ratings})
    return pool


def _draft(plan: dict, players: list[dict], board: list[str] | None = None) -> list[dict]:
    """Rounds of picks, worst record first, until every roster is back to 48 (or can't pay
    for more). Each team takes the best prospect at its thinnest position; the Herons take
    the best one left on the owner's `board` (prospect ids), while there is one."""
    cap, roster_max = plan["league"]["rules"]["salary_cap"], plan["league"]["rules"]["roster_max"]
    order, pool = plan["order"], list(plan["pool"])
    rosters = {t: [p for p in players if p["team_id"] == t] for t in order}
    picks, done = [], set()
    while pool and len(done) < len(order):
        for team in order:
            roster = rosters[team]
            if team in done or len(roster) >= min(ROSTER_TARGET, roster_max):
                done.add(team)
                continue
            salary = rookie_salary(len(picks) + 1)
            if sum(p["salary"] for p in roster) + salary > cap or not pool:
                done.add(team)
                continue
            wanted = [x for x in pool if team == OUR_TEAM and board and x["id"] in board]
            short = {pos: n - sum(p["position"] == pos for p in roster) for pos, n in ROSTER_COUNTS.items()}
            best = (max(wanted, key=lambda x: x["overall"]) if wanted else
                    max(pool, key=lambda x: (short[x["position"]] > 0, short[x["position"]], x["overall"])))
            pool.remove(best)
            rookie = {**best, "prospect_id": best["id"], "id": f"R{plan['number'] + 1}-{len(picks) + 1:02d}",
                      "team_id": team, "salary": salary, "contract_years": 3, "games_missed_last_season": 0,
                      "pick": len(picks) + 1}
            roster.append(rookie)
            picks.append(rookie)
    return picks


def _plan(db_file: Path | None) -> dict:
    """The offseason before anyone decides, the same every time for a save: everyone a year
    older, contracts a year shorter, an asking price and length for each contract that's
    up, the draft order and the draft class."""
    if not season.season_over(db_file):
        raise ValueError("The season isn't over yet: play through the final first.")
    league = load_league(db_file)
    db = connect(db_file)
    try:
        seed = db.execute("SELECT seed FROM game").fetchone()[0]
        number = db.execute("SELECT COUNT(*) FROM seasons").fetchone()[0] + 1
    finally:
        db.close()
    rng = random.Random(f"{seed}-offseason-{number}")
    players = _develop(league["players"], rng)
    k = _valuation().curves(players)
    for p in players:
        p["contract_years"] -= 1
        if p["contract_years"] == 0:
            p["ask"], p["ask_years"] = max(1.0, _valuation().market_value(p["position"], p["overall"], k)), \
                rng.randint(1, 3)
    # The class is sized as if every expiring player left, so it's the same whoever re-signs.
    needs = {pos: sum(max(0, n - sum(p["position"] == pos and p["team_id"] == t["id"] and p["contract_years"] > 0
                                     for p in players)) for t in league["teams"])
             for pos, n in ROSTER_COUNTS.items()}
    pool = _prospects(needs, {p["name"] for p in players}, rng)
    order = [r["team_id"] for r in sorted(season.standings(db_file), key=lambda r: -r["rank"])]  # worst first
    return {"league": league, "seed": seed, "number": number, "players": players, "pool": pool, "order": order,
            "new_seed": rng.randrange(2**31)}


def preview(db_file: Path | None = None) -> dict:
    """7.1: what the owner decides on before the next season, with the GM's advice: our
    contracts that are up (each one's asking price) and the draft class (the GM's picks, if
    the owner follows its re-signings)."""
    plan = _plan(db_file)
    cap = plan["league"]["rules"]["salary_cap"]
    ours = [p for p in plan["players"] if p["team_id"] == OUR_TEAM]
    advice = {p["id"] for p in _decide(ours, cap)}
    trial = copy.deepcopy(plan)
    _contracts(trial, None)
    drafted = _draft(trial, [p for p in trial["players"] if p["contract_years"] > 0])
    signed = [p for p in ours if p["contract_years"] > 0]
    return {
        "season": plan["number"] + 1, "cap": cap, "payroll": round(sum(p["salary"] for p in signed), 2),
        "roster": len(signed), "roster_target": ROSTER_TARGET, "rookie_reserve": ROOKIE_RESERVE,
        "expiring": [{"id": p["id"], "name": p["name"], "position": p["position"], "age": p["age"],
                      "overall": p["overall"], "change": p["change"], "salary": p["salary"], "ask": p["ask"],
                      "years": p["ask_years"], "gm": p["id"] in advice}
                     for p in sorted(ours, key=lambda p: -p["overall"]) if p["contract_years"] == 0],
        "order": plan["order"],
        "our_picks": [p["pick"] for p in drafted if p["team_id"] == OUR_TEAM],
        "gm_board": [p["prospect_id"] for p in drafted if p["team_id"] == OUR_TEAM],
        "prospects": sorted(({k: x[k] for k in ("id", "name", "position", "age", "overall", "ratings")}
                             for x in plan["pool"]), key=lambda x: (-x["overall"], x["id"])),
    }


def _ours(p: dict) -> str:
    return f"{p['name']} ({p['position']}, {p['overall']})"


def next_season(db_file: Path | None = None, re_sign: list[str] | None = None,
                board: list[str] | None = None) -> dict:
    """Run the offseason and start the next season at week 1. Returns the offseason report.
    7.1: `re_sign` is the owner's pick of our expiring players to keep, and `board` the
    prospects they want; left out, the rules decide for the Herons as for everyone else."""
    plan = _plan(db_file)
    league, number, seed, new_seed = plan["league"], plan["number"], plan["seed"], plan["new_seed"]
    summary = playoffs.summary(db_file)
    kept_memory = [e for e in memory.timeline(db_file) if e["week"] > 0 and memory.kept(e)]
    players = plan["players"]
    re_signed, left = _contracts(plan, re_sign)
    gone = {p["id"] for p in left}
    staying = [p for p in players if p["id"] not in gone]
    drafted = _draft(plan, staying, board)
    taken = {p["prospect_id"] for p in drafted}
    free = ([{**p, "years": p["ask_years"], "last_team_id": p["team_id"]} for p in left]
            + [{**x, "id": f"U{number + 1}-{i + 1:02d}", "ask": 1.0, "years": 1}
               for i, x in enumerate(x for x in plan["pool"] if x["id"] not in taken)])

    ours = [p for p in staying if p["team_id"] == OUR_TEAM]
    risers = sorted((p for p in ours if p["change"] > 0), key=lambda p: -p["change"])[:3]
    fallers = sorted((p for p in ours if p["change"] < 0), key=lambda p: p["change"])[:3]
    report = {
        "season": number + 1, "last_season": {"record": summary["record"], "playoffs": summary["playoffs"]},
        "left": [_ours(p) for p in left if p["team_id"] == OUR_TEAM],
        "re_signed": [f"{_ours(p)}: ${p['salary']:.1f}M for {p['contract_years']} "
                      f"season{'s' if p['contract_years'] > 1 else ''}" for p in re_signed if p["team_id"] == OUR_TEAM],
        "drafted": [f"Pick {p['pick']}: {_ours(p)}, age {p['age']}, ${p['salary']:.1f}M"
                    for p in drafted if p["team_id"] == OUR_TEAM],
        "risers": [f"{_ours(p)}, up {p['change']}" for p in risers],
        "fallers": [f"{_ours(p)}, down {-p['change']}" for p in fallers],
        "league": f"Around the league, {len(re_signed)} players re-signed, {len(drafted)} rookies were drafted "
                  f"and {len(free)} are free agents.",
    }

    db = connect(db_file)
    try:
        with db:
            db.execute("INSERT INTO seasons VALUES (?, ?, ?, ?, ?)",
                       (number, seed, json.dumps(summary), json.dumps(kept_memory), json.dumps(report)))
            for table in SEASON_TABLES:
                db.execute(f"DELETE FROM {table}")
            db.execute("DELETE FROM free_agents")  # last summer's unsigned are gone
            goals.clear(db)  # 7.5: the summary above keeps how they went
            free_agency.add(db, free)
            for table, column in (("depth_chart", "player_id"), ("ratings", "player_id"),
                                  ("contracts", "player_id"), ("players", "id")):
                db.executemany(f"DELETE FROM {table} WHERE {column} = ?", [(i,) for i in gone])
            db.executemany("UPDATE players SET age = ?, overall = ? WHERE id = ?",
                           [(p["age"], p["overall"], p["id"]) for p in staying])
            db.executemany("UPDATE ratings SET value = ? WHERE player_id = ? AND rating = ?",
                           [(v, p["id"], k) for p in staying for k, v in p["ratings"].items()])
            db.executemany("UPDATE contracts SET salary = ?, years_left = ? WHERE player_id = ?",
                           [(p["salary"], p["contract_years"], p["id"]) for p in staying])
            db.executemany("INSERT INTO players VALUES (?, ?, ?, ?, ?, ?, 0)",
                           [(p["id"], p["team_id"], p["name"], p["position"], p["age"], p["overall"]) for p in drafted])
            db.executemany("INSERT INTO ratings VALUES (?, ?, ?)",
                           [(p["id"], k, v) for p in drafted for k, v in p["ratings"].items()])
            db.executemany("INSERT INTO contracts VALUES (?, ?, ?)",
                           [(p["id"], p["salary"], p["contract_years"]) for p in drafted])
            db.execute("UPDATE game SET current_week = 1, seed = ?", (new_seed,))
            schedule = season.make_schedule([t["id"] for t in league["teams"]], league["rules"]["season_games"],
                                            new_seed)
            db.executemany("INSERT INTO games (week, home_team_id, away_team_id) VALUES (?, ?, ?)", schedule)
    finally:
        db.close()
    return report
