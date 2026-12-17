"""Coaching on game day (task 5.1, finishing G8's "Coaching's suggested call").

Two pieces of advice for the owner before and during our game:

- **The game plan**, once a week. Plain Python reads the matchup from the
  simulator's own numbers (`facts()`): how each of our plays matches up against
  this opponent's defense and theirs against ours, the opponent's real play-call
  mix so far this season (the League Office's `get_team_tendencies`), and who is
  hurt on both sides. The head coach (the Coaching agent's voice, one model call
  with the facts and no tools, like the GM's briefing) writes a short plan from
  them, and every number in it is checked against the facts. A plan that checks
  out is kept in the save (`game_plans`); without a key, or if no draft checks
  out, the plain notes (`notes()`) stand in.
- **The suggested call**, at every call in Call it (G8). Plain Python and no
  model: on offense, the play that fits the situation best, leaning toward our
  matchups (the simulator's own situational weights); on defense, the call that
  holds down what this offense is likely to run here, against our units. `suggest()` only reads the
  game, so a suggestion never changes the replay.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from agno.agent import Agent
from pydantic import BaseModel, Field

from agents import league_db, memo, season, skills, tools
from agents.analytics import specialist_model
from agents.simulator import (DEFENSE_CALLS, MATCHUP, OFFENSE_PLAYS, UNITS, Game, Situation, defense_weights,
                              field_goal_distance, hurrying, in_field_goal_range, kick_helps, offense_weights,
                              soften, wants_spike)

OFFENSE_LABELS = {"run_inside": "Run inside", "run_outside": "Run outside", "pass_short": "Short pass",
                  "pass_deep": "Deep pass", "play_action": "Play action", "screen": "Screen", "punt": "Punt",
                  "field_goal": "Field goal", "kneel": "Kneel", "spike": "Spike"}
DEFENSE_LABELS = {"base": "Base", "blitz": "Blitz", "cover_2": "Cover 2", "deep_zone": "Deep zone",
                  "run_stuff": "Run stuff"}
UNIT_NAMES = {"inside_run": "inside run", "outside_run": "outside run", "short_pass": "short passing",
              "deep_pass": "deep passing", "screen": "screen game", "run_defense": "run defense",
              "short_coverage": "short coverage", "deep_coverage": "deep coverage", "screen_defense": "screen defense"}
ATTEMPTS = 3  # a draft and up to two rewrites, as for the briefing


def _signed(x: float) -> str:
    return f"{x:+.1f}"


def _edge(game: Game, offense: str, defense: str, play: str) -> float:
    unit, against = UNITS[play]
    return soften(game._unit(offense, unit) - game._unit(defense, against))


def _down_text(sit: Situation) -> str:
    if sit.quarter >= 5:
        return "overtime"
    if hurrying(sit):
        return "the two-minute drill"
    to_go = "goal" if sit.yardline + sit.distance >= 100 else str(sit.distance)
    return f"{['', '1st', '2nd', '3rd', '4th'][sit.down]} and {to_go}"


# ---- The suggested call (G8) -------------------------------------------------------

def _best_play(game: Game, sit: Situation, us: str, them: str) -> tuple[str, float]:
    """The play that fits the situation best, leaning toward our matchups (the simulator's own
    situational weights, which already lean that way), and its expected edge against the calls
    this defense is likely to make. Picking on the edge alone runs inside far too often: a
    matchup number isn't the whole payoff of a play, and over 300 seeded games that scored about
    four points a game less than the AI's calls; this scores about the same."""
    fits = offense_weights(sit, game.teams[us], game.teams[them])
    likely = defense_weights(sit, game.teams[them], game.teams[us])
    total = sum(likely.values()) or 1.0
    best = max(OFFENSE_PLAYS, key=lambda p: fits[p])
    return best, _edge(game, us, them, best) + sum(w / total * MATCHUP[best][call] for call, w in likely.items())


def _suggest_offense(game: Game, sit: Situation, us: str) -> dict:
    them = sit.defense
    offense = game.teams[us]
    timeouts = sit.timeouts[us]
    fg_range = in_field_goal_range(sit, offense)
    kick = f"Field goal ({field_goal_distance(sit.yardline)} yds)"
    end_of_half = sit.quarter in (2, 4) or sit.quarter >= 5

    def say(call, reason):
        return {"call": call, "label": OFFENSE_LABELS[call] if call != "field_goal" else kick, "reason": reason}

    if sit.quarter >= 4 and sit.lead > 0 and sit.clock <= 38 * (4 - sit.down - sit.timeouts[them]) + 2:
        return say("kneel", "We're ahead and they can't stop the clock in time: kneel it out.")
    if end_of_half and fg_range and kick_helps(sit) and sit.clock <= (8 if timeouts else 14):
        return say("field_goal", "Time for one more snap at most: take the points.")
    if wants_spike(sit, offense):
        return say("spike", "No timeouts and the clock is running: spike it and save the time.")
    go_for_it = ""
    if sit.down == 4:
        trailing_late = sit.quarter >= 4 and sit.lead < 0 and (sit.clock <= 300 or hurrying(sit))
        if trailing_late and fg_range and sit.lead >= -3:
            return say("field_goal", "A field goal ties or wins it.")
        short_and_safe = sit.distance <= 1 and sit.yardline >= 35
        if not (trailing_late or short_and_safe):
            if fg_range:
                return say("field_goal", "4th down in range: take the points.")
            return say("punt", "4th down out of field-goal range: punt and play defense.")
        go_for_it = "Go for it. " if trailing_late else "Go for it on 4th and 1. "
    play, edge = _best_play(game, sit, us, them)
    return say(play, f"{go_for_it}What fits {_down_text(sit)} best, leaning on our matchups: {_signed(edge)} "
                     f"against the calls their defense is likely to make here.")


def _suggest_defense(game: Game, sit: Situation, us: str) -> dict:
    them = sit.offense
    likely = offense_weights(sit, game.teams[them], game.teams[us])
    total = sum(likely.values()) or 1.0
    share = {p: w / total for p, w in likely.items()}

    def allowed(call):
        return sum(s * (_edge(game, them, us, p) + MATCHUP[p][call]) for p, s in share.items())

    best = min(DEFENSE_CALLS, key=allowed)
    first, second = sorted(share, key=lambda p: -share[p])[:2]
    return {"call": best, "label": DEFENSE_LABELS[best],
            "reason": f"On {_down_text(sit)} they're most likely to call {OFFENSE_LABELS[first].lower()} "
                      f"({share[first]:.0%}) or {OFFENSE_LABELS[second].lower()} ({share[second]:.0%}). "
                      f"{DEFENSE_LABELS[best]} holds their expected matchup to {_signed(allowed(best))}."}


def suggest(game: Game, team_id: str) -> dict | None:
    """Coaching's call for our next snap, with its reason; None if the game is over."""
    if game.over:
        return None
    sit = game.situation()
    return _suggest_offense(game, sit, team_id) if sit.offense == team_id else _suggest_defense(game, sit, team_id)


# ---- The facts for this week's plan -------------------------------------------------

def _our_game_row(db, our: str):
    week = db.execute("SELECT current_week FROM game").fetchone()[0]
    return db.execute("SELECT * FROM games WHERE week = ? AND ? IN (home_team_id, away_team_id) "
                      "AND home_score IS NULL", (week, our)).fetchone()


def _mix(shares: dict, n: int = 3) -> list[str]:
    return [f"{OFFENSE_LABELS.get(k, DEFENSE_LABELS.get(k, k)).lower()} {round(v * 100)}%"
            for k, v in list(shares.items())[:n]]


def _matchups(game: Game, offense: str, defense: str) -> list[dict]:
    rows = [{"play": OFFENSE_LABELS[p].lower(), "unit": UNIT_NAMES[UNITS[p][0]], "against": UNIT_NAMES[UNITS[p][1]],
             "edge": round(_edge(game, offense, defense, p), 1)} for p in OFFENSE_PLAYS]
    return sorted(rows, key=lambda r: -r["edge"])


def facts(db_file: Path | None = None) -> dict | None:
    """Everything this week's game plan may say, from the simulator's numbers and the
    season's play log; None when we have no game left to play this week."""
    db = league_db.connect(db_file)
    try:
        our = league_db.setting(db, "our_team", "HAR")
        row = _our_game_row(db, our)
        if row is None:
            return None
        game = season.new_game(db, row)
    finally:
        db.close()
    them = row["away_team_id"] if row["home_team_id"] == our else row["home_team_id"]
    teams = {t["id"]: t for t in json.loads(tools.list_teams())["teams"]}
    table = {r["team_id"]: r for r in season.standings()}
    record = table[them]
    tendencies = json.loads(tools.get_team_tendencies(them))
    out = {"week": row["week"], "opponent": f"{teams[them]['city']} {teams[them]['name']}",
           "where": "at home" if row["home_team_id"] == our else "away",
           "their_record": f"{record['wins']}-{record['losses']}" + (f"-{record['ties']}" if record["ties"] else ""),
           "our_offense_matchups": _matchups(game, our, them),  # best first: + favours us
           "their_offense_matchups": _matchups(game, them, our),  # best first: + favours them
           "their_tendencies": {"plays_sampled": tendencies["plays_sampled"]}}
    if tendencies["plays_sampled"]:
        out["their_tendencies"].update(
            offense=_mix(tendencies["offense_play_mix"]),
            on_3rd_and_4th_and_7_plus=_mix(tendencies["offense_mix_3rd_4th_and_7_plus"], 2),
            defense=_mix(tendencies["defense_call_mix"]))
    # Their most likely plays overall (the season's mix), and the call that holds them down best.
    mix = tendencies["offense_play_mix"] or {p: 1 / len(OFFENSE_PLAYS) for p in OFFENSE_PLAYS}

    def allowed(call):
        return sum(s * (_edge(game, them, our, p) + MATCHUP[p][call]) for p, s in mix.items() if p in MATCHUP)

    best = min(DEFENSE_CALLS, key=allowed)
    out["best_defensive_call_overall"] = {"call": DEFENSE_LABELS[best].lower(),
                                          "their_expected_matchup": round(allowed(best), 1)}
    for side, team_id in (("our_injuries", our), ("their_injuries", them)):
        out[side] = [f"{i['name']} ({i['position']}), out {i['games_remaining']} more "
                     f"game{'s' if i['games_remaining'] != 1 else ''}" for i in league_db.current_injuries(team_id, db_file)]
    return out


def notes(known: dict | None) -> list[str]:
    """The plain-Python game plan: what the owner sees without a key, or while the coach writes."""
    if known is None:
        return []
    ours, theirs = known["our_offense_matchups"], known["their_offense_matchups"]
    lines = [f"Lean on: {ours[0]['play']} ({_signed(ours[0]['edge'])}, our {ours[0]['unit']} against their "
             f"{ours[0]['against']}) and {ours[1]['play']} ({_signed(ours[1]['edge'])}).",
             f"Watch for: their {theirs[0]['play']} ({_signed(theirs[0]['edge'])} against our {theirs[0]['against']}).",
             f"Best defensive call against their usual mix: {known['best_defensive_call_overall']['call']}."]
    t = known["their_tendencies"]
    if t["plays_sampled"]:
        lines.append(f"Their offense so far ({t['plays_sampled']} plays): {', '.join(t['offense'])}."
                     + (f" On 3rd or 4th and 7+: {', '.join(t['on_3rd_and_4th_and_7_plus'])}."
                        if t["on_3rd_and_4th_and_7_plus"] else ""))
    else:
        lines.append("No games played yet, so no tendencies to read: the matchups are the plan.")
    if known["our_injuries"]:
        lines.append(f"Out for us: {'; '.join(known['our_injuries'])}.")
    if known["their_injuries"]:
        lines.append(f"Out for them: {'; '.join(known['their_injuries'])}.")
    return lines


# ---- The head coach writes it ---------------------------------------------------------

INSTRUCTIONS = [
    "You are the head coach of the Harbor City Herons (team id HAR), writing the owner a short game plan "
    "for this week's game.",
    "You get the matchup facts as JSON. A matchup's `edge` is in rating points: positive favours the "
    "offense. `our_offense_matchups` are our plays against their defense, best first; "
    "`their_offense_matchups` are their plays against our defense, most dangerous first. "
    "`their_tendencies` is how they have really called plays this season.",
    "Use only those facts. Every number you write must appear in the facts exactly as given: don't add, "
    "subtract, average or round. If something isn't in the facts, leave it out.",
    "Say what we lean on, what we guard against and which defensive call fits their habits, and name "
    "anyone hurt who matters. Pick the two or three numbers that make the case; don't list every matchup.",
    "With plays_sampled at 0 there is no film on them yet: say so in words, without the number, and plan "
    "from the matchups.",
    "The house style:\n" + skills.section("front-office-memo", "House style"),
    "`headline` is at most 12 words; `paragraphs` are two or three short paragraphs of at most three "
    "sentences each; `keys` are two or three keys to the game, one short sentence each.",
]


class GamePlan(BaseModel):
    headline: str = Field(description="The plan in one line, at most 12 words.")
    paragraphs: list[str] = Field(description="Two or three short paragraphs, one to three sentences each.")
    keys: list[str] = Field(description="Two or three keys to the game, one short sentence each.")


def unknown_numbers(plan: GamePlan, known: dict) -> list[str]:
    return memo.unknown_numbers(" ".join([plan.headline, *plan.paragraphs, *plan.keys]), known)


def style_problems(plan: GamePlan) -> list[str]:
    problems = memo.style_problems(plan.headline, plan.paragraphs)
    if not 1 <= len(plan.keys) <= 3:
        problems.append(f"{len(plan.keys)} keys; write two or three")
    if any(len(memo.sentences(k)) > 1 for k in plan.keys):
        problems.append("a key has more than one sentence")
    if hype := memo.hype_words(" ".join(plan.keys)):
        problems.append(f"hype words: {', '.join(hype)}")
    return problems


def build_coach(debug: bool = False) -> Agent:
    """The head coach writing the plan. No tools: the facts come in the message."""
    return Agent(name="Coaching", model=specialist_model(), instructions=league_db.named(INSTRUCTIONS),
                 output_schema=GamePlan, debug_mode=debug)


async def write(known: dict, agent: Agent | None = None) -> tuple[GamePlan | None, list[dict]]:
    """The coach's plan from the facts, or None if no draft's numbers check out, and each
    attempt's usage and what it got wrong."""
    agent = agent or build_coach()
    facts_text = f"This week's matchup facts:\n{json.dumps(known, indent=2)}"
    prompt, attempts, fallback = facts_text, [], None
    for _ in range(ATTEMPTS):
        run = await agent.arun(prompt)
        metrics = run.metrics
        attempt = {"input_tokens": getattr(metrics, "input_tokens", None),
                   "output_tokens": getattr(metrics, "output_tokens", None), "cost": getattr(metrics, "cost", None)}
        attempts.append(attempt)
        if not isinstance(run.content, GamePlan):
            attempt["problem"] = "no plan came back"
            continue
        if wrong := unknown_numbers(run.content, known):
            attempt["problem"] = f"numbers not in the facts: {', '.join(wrong)}"
            prompt = (f"{facts_text}\n\nYour last draft used numbers that are not in the facts: {', '.join(wrong)}. "
                      "Write it again using only numbers that appear in the facts.")
            continue
        if not (style := style_problems(run.content)):
            return run.content, attempts
        attempt["problem"] = f"style: {'; '.join(style)}"
        fallback = fallback or run.content
        prompt = (f"{facts_text}\n\nYour last draft's numbers were right, but it broke the house style: "
                  f"{'; '.join(style)}. Write it again, fixing that and keeping every number as given.")
    return fallback, attempts


# ---- Keeping it in the save -------------------------------------------------------------

def stored(week: int, db_file: Path | None = None) -> dict | None:
    db = league_db.connect(db_file)
    try:
        row = db.execute("SELECT * FROM game_plans WHERE week = ?", (week,)).fetchone()
    finally:
        db.close()
    return None if row is None else {"week": row["week"], **json.loads(row["plan"]), "written": row["written"],
                                     "cost": row["cost"]}


def _store(week: int, plan: GamePlan, cost: float | None, db_file: Path | None = None) -> None:
    db = league_db.connect(db_file)
    try:
        with db:
            db.execute("INSERT OR IGNORE INTO game_plans (week, plan, written, cost) VALUES (?, ?, ?, ?)",
                       (week, plan.model_dump_json(), datetime.now(timezone.utc).isoformat(timespec="seconds"), cost))
    finally:
        db.close()


async def this_week(agent: Agent | None = None, db_file: Path | None = None) -> dict:
    """This week's game plan: the one in the save, or one the coach writes now. Raises
    ValueError when there's no game to plan, or no draft checks out (the notes stand in)."""
    week = season.current_week(db_file)
    if (kept := stored(week, db_file)) is not None:
        return kept
    known = facts(db_file)
    if known is None:
        raise ValueError("We have no game left to plan this week.")
    plan, attempts = await write(known, agent)
    if plan is None:
        problems = "; ".join(a["problem"] for a in attempts if a.get("problem"))
        raise ValueError(f"The coach's game plan didn't check out against the matchup ({problems}). "
                         "The notes stand in for it this week.")
    costs = [a["cost"] for a in attempts if a["cost"] is not None]
    _store(week, plan, round(sum(costs), 6) if costs else None, db_file)
    return stored(week, db_file)
