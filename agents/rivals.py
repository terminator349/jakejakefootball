"""The rival GMs (tasks 2.2 and G5): the other five teams' front offices.

2.2: a rival answers the offers made to it, accepting, rejecting or countering.
G5: between weeks, the rivals act on their own: they trade with each other and
make offers to us, so the league changes even when the owner does nothing.

Plain Python owns every number and every limit. A rival scores a trade with the
same formula every team uses (agents/negotiation.py), and the counteroffers it
may make are worked out here: one more player from the team that offered,
chosen so the trade then scores enough for the rival and is legal. With an API
key, the rival's GM makes the call inside those limits and writes the reply,
in its team's own voice:

    accept   only if the trade scores at least its margin, less a little latitude
    counter  only with one of the options worked out here
    reject   always allowed

Its decision is then carried out on the Trade Desk (2.1), which checks the
league rules again. Without a key, or if the model's answer breaks those
limits, the rules decide on their own: accept at the margin, else counter with
the best option, else reject.

Between weeks everything is plain Python and seeded by the season's seed and
the week, so the same save and the same moves give the same league. The
rivals then answer any of our offers still open, take back their own offers to
us from an earlier week, and, before the deadline, may make one trade between
themselves and one offer to us.
"""

import json
import random
from pathlib import Path
from typing import Literal

from agno.agent import Agent
from pydantic import BaseModel, Field

from agents import difficulty, negotiation, orders, rules
from agents import trade_desk as desk
from agents.league_db import connect, load_league

OUR_TEAM = "HAR"
COUNTER_OPTIONS = 3
LATITUDE = 0.5          # how far below its margin a rival's GM may still say yes
TRY_CHANCE = 0.35       # each week, the chance each rival looks for a trade with another rival
OFFER_CHANCE = 0.4      # each week, the chance a rival makes us an offer
TARGETS_TRIED = 6       # players a rival looks at for each of its two weakest positions
OUR_FLOOR = -1.0        # a rival's offer to us must look at least this good from our side

# Each rival front office's character, for the voice of its GM's replies.
PERSONAS = {
    "MES": "the Mesa Verde Coyotes. You want to win now: you'll pay for a starter, and you talk like it.",
    "IRN": "the Iron Falls Foundry. You're patient builders: you like young players and fair contracts, and you're plain-spoken.",
    "LAK": "the Lakeshore Loons. You trade on the numbers and say so, briefly.",
    "SUM": "the Summit Sherpas. You're deep and careful: you protect your depth and ask for a lot.",
    "DEL": "the Delta Bay Gators. You're aggressive and friendly, and you like a deal that gets done.",
}

# 6.1: the same characters in numbers, for dealing with us. Plain Python, like the margins:
#   tilt      added to the rival's margin: below 0 it takes slightly worse deals, above 0 it wants more
#   patience  how many times we may counter back on one trade before it walks away
#   grudge    how much its memory of us moves its price (0: it trades on today's numbers only)
PERSONALITIES = {
    "MES": {"style": "win-now", "tilt": -0.25, "patience": 2, "grudge": 0.5},
    "IRN": {"style": "patient builders", "tilt": 0.0, "patience": 4, "grudge": 1.0},
    "LAK": {"style": "by the numbers", "tilt": 0.0, "patience": 3, "grudge": 0.0},
    "SUM": {"style": "careful and deep", "tilt": 0.0, "patience": 2, "grudge": 1.0},
    "DEL": {"style": "deal-makers", "tilt": -0.25, "patience": 4, "grudge": 0.5},
}
PLAIN = {"style": "even-handed", "tilt": 0.0, "patience": 3, "grudge": 0.5}
GOODWILL_PRICE = 0.25   # $M on the margin per point of goodwill, at a full grudge
GOODWILL_LIMIT = 4.0    # the relationship counts this far either way
# What a rival remembers, and how much each moves the relationship.
GOODWILL = {"trade": 1.0, "lowball": -1.0, "turned_down": -0.5, "walked_away": -1.0}


def personality(team_id: str) -> dict:
    return PERSONALITIES.get(team_id, PLAIN)


def remember(team_id: str, kind: str, text: str, proposal_id: int | None, db_file: Path | None) -> None:
    """A rival notes something about dealing with us (6.1)."""
    if team_id == OUR_TEAM:
        return
    db = connect(db_file)
    try:
        with db:
            week = db.execute("SELECT current_week FROM game").fetchone()[0]
            db.execute("INSERT INTO rival_memory (week, team_id, kind, goodwill, text, proposal_id) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (week, team_id, kind, GOODWILL[kind], text, proposal_id))
    finally:
        db.close()


def relationship(team_id: str, db_file: Path | None = None) -> dict:
    """How a rival feels about us, from what it remembers: goodwill, a word for it, and
    the things it remembers, newest first."""
    db = connect(db_file)
    try:
        rows = db.execute("SELECT week, kind, goodwill, text FROM rival_memory WHERE team_id = ? ORDER BY id DESC",
                          (team_id,)).fetchall()
    finally:
        db.close()
    goodwill = max(-GOODWILL_LIMIT, min(GOODWILL_LIMIT, sum(r["goodwill"] for r in rows)))
    mood = "warm" if goodwill >= 1 else "cold" if goodwill <= -1 else "neutral"
    return {"team_id": team_id, "goodwill": goodwill, "mood": mood, **personality(team_id),
            "memories": [{"week": r["week"], "kind": r["kind"], "text": r["text"]} for r in rows[:5]]}


def relations(db_file: Path | None = None) -> list[dict]:
    """7.4: a card for each rival front office: its character, its mood toward us, what it
    remembers, and what that memory does to its price (`price`, $M on its margin; + dearer)."""
    league = load_league(db_file)
    out = []
    for t in league["teams"]:
        if t["id"] == OUR_TEAM:
            continue
        r = relationship(t["id"], db_file)
        out.append({**r, "team": f"{t['city']} {t['name']}",
                    "price": round(-r["grudge"] * GOODWILL_PRICE * r["goodwill"], 2) + 0.0})  # + 0.0: no -0.0
    return out


def asking_margin(league: dict, team_id: str, db_file: Path | None) -> float:
    """What a rival needs a trade with us to score: the difficulty's margin, its
    character's tilt, and its memory of us (good dealings make it cheaper)."""
    p = personality(team_id)
    goodwill = relationship(team_id, db_file)["goodwill"]
    return round(difficulty.margin(league, team_id) + p["tilt"] - p["grudge"] * GOODWILL_PRICE * goodwill, 2)


def _with_margin(appraisal: dict, needed: float) -> dict:
    verdict = ("accept" if appraisal["score"] >= needed else
               "reject" if appraisal["score"] < negotiation.REJECT_BELOW else "counter")
    return {**appraisal, "margin": needed, "verdict": verdict}


def rounds(proposal_id: int, db_file: Path | None) -> int:
    """How many offers we've made in a chain of counteroffers, up to this proposal."""
    db = connect(db_file)
    try:
        count, pid = 0, proposal_id
        while pid is not None:
            row = db.execute("SELECT from_team_id, counter_of FROM trade_proposals WHERE id = ?", (pid,)).fetchone()
            if row is None:
                break
            count += row["from_team_id"] == OUR_TEAM
            pid = row["counter_of"]
        return count
    finally:
        db.close()


# ---- Scoring and counteroffers (plain Python) ---------------------------------------------

def _fits(league: dict, team: str, sends: list[str], gets: list[str], by_id: dict) -> bool:
    """Roster size and the hard cap for one team after a trade, from the league in memory."""
    rules_ = league["rules"]
    roster = [p for p in league["players"] if p["team_id"] == team]
    size = len(roster) - len(sends) + len(gets)
    payroll = sum(p["salary"] for p in roster) - sum(by_id[p]["salary"] for p in sends) \
        + sum(by_id[p]["salary"] for p in gets)
    return rules_["roster_min"] <= size <= rules_["roster_max"] and payroll <= rules_["salary_cap"] + 1e-9


def _legal(league: dict, a: str, a_sends: list[str], b: str, b_sends: list[str], by_id: dict) -> bool:
    return _fits(league, a, a_sends, b_sends, by_id) and _fits(league, b, b_sends, a_sends, by_id)


def _scores(league: dict, a: str, a_sends: list[str], b: str, b_sends: list[str]) -> tuple[dict, dict]:
    return (difficulty.appraise(league, desk._side(league, a, a_sends, b_sends)),
            difficulty.appraise(league, desk._side(league, b, b_sends, a_sends)))


def _card(p: dict) -> dict:
    return {"id": p["id"], "name": p["name"], "position": p["position"], "overall": p["overall"],
            "salary": p["salary"], "years_left": p["contract_years"]}


def counter_options(league: dict, proposer: str, proposer_sends: list[str], rival: str,
                    rival_sends: list[str], limit: int = COUNTER_OPTIONS, needed: float | None = None) -> list[dict]:
    """Counteroffers the rival may make: the same trade plus one more of the proposer's
    players, legal and scoring at least the rival's margin (`needed`, if given). Asks that
    still leave the proposer better off come first, and the smallest asks first among those."""
    by_id = {p["id"]: p for p in league["players"]}
    needed = difficulty.margin(league, rival) if needed is None else needed
    options = []
    for p in league["players"]:
        if p["team_id"] != proposer or p["id"] in proposer_sends:
            continue
        sends = proposer_sends + [p["id"]]
        if not _legal(league, proposer, sends, rival, rival_sends, by_id):
            continue
        theirs, ours = _scores(league, proposer, sends, rival, rival_sends)
        if ours["score"] >= needed:
            options.append({"add": _card(p), "rival_score": ours["score"], "proposer_score": theirs["score"]})
    options.sort(key=lambda o: (o["proposer_score"] < 0, o["rival_score"]))
    return options[:limit]


def policy(appraisal: dict, options: list[dict]) -> tuple[str, int | None]:
    """What the rules decide on their own: accept at the margin, else the best counter, else no."""
    if appraisal["score"] >= appraisal["margin"]:
        return "accept", None
    if appraisal["verdict"] == "counter" and options:
        return "counter", 0
    return "reject", None


def policy_message(decision: str, option: dict | None, mood: str = "neutral") -> str:
    if decision == "accept":
        return {"warm": "Deal. Always good doing business with you.", "cold": "Fine. Deal."}.get(mood, "Deal.")
    if decision == "counter":
        add = option["add"]
        ask = f"Add {add['name']} ({add['position']}) and you have a deal."
        return {"warm": f"We're nearly there. {ask}", "cold": f"After last time, we need more. {ask}"}.get(
            mood, f"Close. {ask}")
    return ("That doesn't work for us: it costs us more than it gives us."
            + (" And we haven't forgotten how the last one went." if mood == "cold" else ""))


WALK_AWAY = "We've gone back and forth enough on this one. We're done talking about it."


# ---- The rival's GM (a model, inside those limits) -------------------------------------------

class RivalDecision(BaseModel):
    decision: Literal["accept", "reject", "counter"] = Field(description="Your answer to the offer.")
    option: int | None = Field(description="For a counter, the number of the counteroffer you choose "
                                           "(1, 2 or 3). Null otherwise.")
    message: str = Field(description="One or two sentences to the other team's GM, in your own voice. "
                                     "Name only players and numbers given to you.")


def build_rival_gm(team_id: str, debug: bool = False) -> Agent:
    from agents.analytics import specialist_model
    return Agent(
        name=f"{team_id} GM", model=specialist_model(), output_schema=RivalDecision, debug_mode=debug,
        instructions=[
            f"You are the general manager of {PERSONAS.get(team_id, team_id)}",
            "You remember how this team has dealt with you before, and it shows in how you talk to them: "
            "warm with a team that has treated you well, cool with one that hasn't. Mention the history "
            "only as it's given to you.",
            "Another team has offered you a trade. You get what the trade does for your team, the score your "
            "front office puts on it, and the answers you may give. Choose one, and write the other GM a short "
            "reply in your own voice.",
            "You may accept only if accepting is listed as allowed. You may counter only with one of the listed "
            "counteroffers, by its number. You may always reject.",
            "Use only the players and numbers in the message. Don't promise anything beyond this trade.",
            "Write like a GM on the phone: talk about the players, by full name, and what your team needs. Never mention "
            "the answer's number, your front office's score or margin, or unit names with underscores.",
        ])


def _side_text(side: dict, appraisal: dict) -> str:
    def players(cards):
        return ", ".join(f"{p['name']} ({p['position']}, {p['overall']} overall, ${p['salary']:.2f}M, "
                         f"{p['years_left']} yrs)" for p in cards) or "nobody"
    units = ", ".join(f"{u['unit']} {u['change']:+.2f}" for u in side["unit_changes"][:5]) or "none"
    return (f"You get: {players(side['gets'])}\nYou give: {players(side['gives'])}\n"
            f"Your payroll changes by ${side['salary_change']:+.2f}M. Your units: {units}.\n"
            f"Your front office's score: {appraisal['score']:+.2f} (you accept at {appraisal['margin']:+.2f}).")


def decision_prompt(offer: dict, side: dict, appraisal: dict, options: list[dict], may_accept: bool,
                    history: dict | None = None, talks: tuple[int, int] | None = None) -> str:
    lines = [f"{offer['from_team_id']} offers you a trade."]
    if offer["note"]:
        lines.append(f"Their note: \"{offer['note']}\"")
    if history is not None:
        remembered = "; ".join(f"week {m['week']}: {m['text'].rstrip('.')}" for m in history["memories"]) \
            or "nothing yet"
        lines.append(f"Your history with them ({history['mood']}): {remembered}.")
    if talks is not None and talks[0] > 1:
        lines.append(f"This is round {talks[0]} of talks on this trade; you'll go {talks[1]} rounds at most.")
    lines += [_side_text(side, appraisal), "", "Answers you may give:",
              "- accept" + ("" if may_accept else " (NOT allowed: it doesn't score enough)"), "- reject"]
    for i, o in enumerate(options, 1):
        add = o["add"]
        lines.append(f"- counter {i}: ask for {add['name']} ({add['position']}, {add['overall']} overall, "
                     f"${add['salary']:.2f}M) as well; your score would be {o['rival_score']:+.2f}")
    if not options:
        lines.append("- (no counteroffer works)")
    return "\n".join(lines)


async def _model_decision(agent: Agent, prompt: str, may_accept: bool, options: list[dict]):
    run = await agent.arun(prompt)
    usage = orders._usage(run)
    d = run.content
    if not isinstance(d, RivalDecision) or not d.message.strip():
        return None, usage
    if d.decision == "accept" and not may_accept:
        return None, usage
    if d.decision == "counter":
        if not d.option or not 1 <= d.option <= len(options):
            return None, usage
        return ("counter", d.option - 1, d.message.strip()), usage
    return (d.decision, None, d.message.strip()), usage


# ---- Answering an offer (2.2) ----------------------------------------------------------------

def _prepare(proposal_id: int, db_file: Path | None) -> dict:
    """Everything a rival weighs before answering an open offer made to it."""
    offer = desk.proposal(proposal_id, db_file)
    rival, proposer = offer["to_team_id"], offer["from_team_id"]
    if rival == OUR_TEAM:
        raise orders.OrderError(f"Proposal #{proposal_id} was made to us: the owner answers it.")
    if offer["status"] != "open":
        raise orders.OrderError(f"Proposal #{proposal_id} is {offer['status']}, not open.")
    ctx = {"offer": offer, "rival": rival, "proposer": proposer,
           "sends": [p["id"] for p in offer["sends"]],          # what the proposer gives
           "receives": [p["id"] for p in offer["receives"]]}    # what the rival gives
    if offer["rules_now"]["legal"]:
        league = load_league(db_file)
        ctx["side"] = desk._side(league, rival, ctx["receives"], ctx["sends"])
        ctx["appraisal"] = difficulty.appraise(league, ctx["side"])
        needed = None
        if proposer == OUR_TEAM:  # 6.1: its character and its memory of us set its price
            needed = asking_margin(league, rival, db_file)
            ctx["appraisal"] = _with_margin(ctx["appraisal"], needed)
        ctx["options"] = counter_options(league, proposer, ctx["sends"], rival, ctx["receives"], needed=needed)
    if proposer == OUR_TEAM:
        ctx["history"] = relationship(rival, db_file)
        ctx["round"], ctx["patience"] = rounds(proposal_id, db_file), personality(rival)["patience"]
    return ctx


def _carry_out(ctx: dict, decision: str, index: int | None, message: str | None, by: str,
               cost: float | None, db_file: Path | None) -> dict:
    pid, rival = ctx["offer"]["id"], ctx["rival"]
    out = {"proposal_id": pid, "team_id": rival, "by": by, "cost": cost, "appraisal": ctx.get("appraisal")}
    if "appraisal" not in ctx:  # the league changed since it was offered
        message = "It breaks the league rules now: " + " ".join(
            v["message"] for v in ctx["offer"]["rules_now"]["violations"])
        desk.respond(pid, rival, "reject", message, db_file)
        return {**out, "decision": "reject", "message": message, "offer": desk.proposal(pid, db_file)}
    ours = ctx["proposer"] == OUR_TEAM
    if decision == "counter" and ours and ctx["round"] > ctx["patience"]:
        # 6.1: we've countered back more times than it will haggle; it walks away.
        decision, index, message = "reject", None, WALK_AWAY
        remember(rival, "walked_away", f"They dragged out talks on offer #{pid} until we walked away.", pid, db_file)
    option = ctx["options"][index] if index is not None else None
    message = message or policy_message(decision, option, ctx.get("history", {}).get("mood", "neutral"))
    if decision == "counter":
        made = desk.counter(pid, rival, ctx["receives"], ctx["sends"] + [option["add"]["id"]], message, db_file)
        out["counter"] = made.get("proposal")
        if not made["proposed"]:  # the league changed under us: say no instead
            desk.respond(pid, rival, "reject", message, db_file)
            decision = "reject"
    else:
        out["trade"] = desk.respond(pid, rival, decision, message, db_file).get("trade")
    if ours and out.get("trade"):
        remember(rival, "trade", _trade_text(ctx["offer"], "Traded with them"), pid, db_file)
    elif ours and decision == "reject" and ctx["appraisal"]["score"] < negotiation.REJECT_BELOW:
        remember(rival, "lowball", _trade_text(ctx["offer"], "They lowballed us, asking"), pid, db_file)
    return {**out, "decision": decision, "message": message, "offer": desk.proposal(pid, db_file)}


def _trade_text(offer: dict, lead: str) -> str:
    """A trade as the rival remembers it: what it gave, what it got."""
    def names(ps):
        return ", ".join(p["name"] for p in ps) or "nobody"
    # `sends` is what the proposer gives; `receives` what it asks for.
    gives, gets = ((offer["receives"], offer["sends"]) if offer["from_team_id"] == OUR_TEAM
                   else (offer["sends"], offer["receives"]))
    return f"{lead}: our {names(gives)} for their {names(gets)}."


def answer_by_rules(proposal_id: int, db_file: Path | None = None) -> dict:
    """The rival answers by the rules alone: no model, the same answer every time."""
    ctx = _prepare(proposal_id, db_file)
    decision, index = policy(ctx["appraisal"], ctx["options"]) if "appraisal" in ctx else ("reject", None)
    return _carry_out(ctx, decision, index, None, "rules", None, db_file)


async def answer_offer(proposal_id: int, db_file: Path | None = None, use_model: bool = True,
                       agent: Agent | None = None) -> dict:
    """The rival an open offer was made to answers it, and the answer is carried out on
    the Trade Desk. With `use_model`, the rival's GM decides within the limits and writes
    the reply; if its answer breaks them, the rules decide."""
    ctx = _prepare(proposal_id, db_file)
    if not use_model or "appraisal" not in ctx:
        decision, index = policy(ctx["appraisal"], ctx["options"]) if "appraisal" in ctx else ("reject", None)
        return _carry_out(ctx, decision, index, None, "rules", None, db_file)
    appraisal, options = ctx["appraisal"], ctx["options"]
    may_accept = appraisal["score"] >= appraisal["margin"] - LATITUDE
    talks = (ctx["round"], ctx["patience"]) if "round" in ctx else None
    made, usage = await _model_decision(agent or build_rival_gm(ctx["rival"]),
                                        decision_prompt(ctx["offer"], ctx["side"], appraisal, options, may_accept,
                                                        ctx.get("history"), talks),
                                        may_accept, options)
    if made is None:
        decision, index = policy(appraisal, options)
        return _carry_out(ctx, decision, index, None, "rules", usage["cost"], db_file)
    decision, index, message = made
    return _carry_out(ctx, decision, index, message, "model", usage["cost"], db_file)


# ---- Offers to us: the owner answers ------------------------------------------------------

def _protected(db_file: Path | None) -> dict[str, dict]:
    return {pid: o for o in orders.orders("active", db_file) for pid in o["terms"]["protected_player_ids"]}


def offers_to_us(db_file: Path | None = None) -> list[dict]:
    """Open offers to the Herons, each with what it does for us and our GM's read on it."""
    out = []
    protected = _protected(db_file)
    league = None
    for offer in desk.proposals(OUR_TEAM, "open", db_file):
        if offer["to_team_id"] != OUR_TEAM:
            continue
        league = league or load_league(db_file)
        we_send = [p["id"] for p in offer["receives"]]
        we_get = [p["id"] for p in offer["sends"]]
        evaluation = desk.evaluate(rules.Trade(OUR_TEAM, we_send, offer["from_team_id"], we_get), db_file)
        rival = relationship(offer["from_team_id"], db_file)
        item = {**offer, "legal_now": evaluation["legal"],
                "problems": [v["message"] for v in evaluation["rules"]["violations"]],
                # 6.1: who we're dealing with, and how many more times we can counter back
                "rival": rival, "rounds_left": max(0, rival["patience"] - rounds(offer["id"], db_file)),
                "our_players": [_card(p) for p in sorted(league["players"], key=lambda p: (p["position"], -p["overall"]))
                                if p["team_id"] == OUR_TEAM and p["id"] not in we_send]}
        if "teams" in evaluation:
            ours = evaluation["teams"][OUR_TEAM]
            item["evaluation"] = summary = orders._summary(evaluation)
            names = {p["id"]: p["name"] for p in load_league(db_file)["players"]}
            for key in ("new_starters", "benched", "starters_lost"):
                summary[key] = [{"id": p, "name": names.get(p, p)} for p in summary[key]]
            item["appraisal"] = ours["appraisal"]
            clashes = [f"{p['name']} ({p['id']}) is protected by your order #{protected[p['id']]['id']} "
                       f"(\"{protected[p['id']]['text']}\")." for p in ours["gives"] if p["id"] in protected]
            item["advice"] = advise(ours["appraisal"], clashes, evaluation["legal"])
            item["clashes"] = clashes
        out.append(item)
    return out


def advise(appraisal: dict, clashes: list[str], legal: bool) -> str:
    """Our GM's read on an offer, by the same measure every team uses (the negotiation skill)."""
    if not legal:
        return "It breaks the league rules now, so it can't go through."
    score = appraisal["score"]
    read = (f"By the league's measure it's worth {score:+.2f} to us"
            + (": I'd take it." if score >= appraisal["margin"] and not clashes else
               "; it's close to even." if abs(score) < appraisal["margin"] else
               ": it costs us more than it gives." if score < 0 else "."))
    if clashes:
        read += " But it breaks your orders: " + " ".join(clashes) + " I'd say no unless you've changed your mind."
    return read


def accept_offer(proposal_id: int, note: str = "", db_file: Path | None = None) -> dict:
    """The owner accepts an offer made to us: the trade is made if the rules still pass."""
    result = desk.respond(proposal_id, OUR_TEAM, "accept", note, db_file)
    if result["accepted"]:
        offer = result["proposal"]
        remember(offer["from_team_id"], "trade", _trade_text(offer, "Traded with them"), proposal_id, db_file)
    return result


def reject_offer(proposal_id: int, note: str = "", db_file: Path | None = None) -> dict:
    result = desk.respond(proposal_id, OUR_TEAM, "reject", note, db_file)
    offer = result["proposal"]
    remember(offer["from_team_id"], "turned_down", _trade_text(offer, "They turned down"), proposal_id, db_file)
    return result


def counter_back(proposal_id: int, take_out: str, put_in: str = "", note: str = "",
                 db_file: Path | None = None) -> dict:
    """6.1, haggling: the owner answers a rival's offer or counteroffer with one change to
    what we'd give: `take_out` one of our players it asked for, and offer `put_in` instead
    (or nobody). The counter goes on the Trade Desk, which checks the rules, and is
    returned for the rival to answer (`answer_offer`)."""
    offer = desk.proposal(proposal_id, db_file)
    if offer["to_team_id"] != OUR_TEAM or offer["status"] != "open":
        raise orders.OrderError(f"Proposal #{proposal_id} isn't an open offer to us.")
    we_give = [p["id"] for p in offer["receives"]]
    if take_out not in we_give:
        raise orders.OrderError(f"{take_out} isn't one of the players {offer['from_team_id']} asked for.")
    we_give = [p for p in we_give if p != take_out] + ([put_in] if put_in else [])
    if not we_give:
        raise orders.OrderError("We have to give them somebody: offer a player in his place.")
    made = desk.counter(proposal_id, OUR_TEAM, we_give, [p["id"] for p in offer["sends"]], note, db_file)
    if not made["proposed"]:
        raise orders.OrderError("That counter breaks the league rules: "
                                + " ".join(v["message"] for v in made["rules"]["violations"]))
    return made["proposal"]


# ---- Between weeks (G5) ------------------------------------------------------------------

def _season(db_file: Path | None) -> tuple[int, int]:
    db = connect(db_file)
    try:
        return tuple(db.execute("SELECT current_week, seed FROM game").fetchone())
    finally:
        db.close()


def _weakest_positions(league: dict, team: str, n: int = 2) -> list[str]:
    starters = league["rules"]["starters_per_position"]

    def avg(team_id, pos):
        best = sorted((p["overall"] for p in league["players"] if p["team_id"] == team_id and p["position"] == pos),
                      reverse=True)[:starters[pos]]
        return sum(best) / len(best)
    teams = [t["id"] for t in league["teams"]]
    gaps = {pos: avg(team, pos) - sum(avg(t, pos) for t in teams) / len(teams) for pos in starters}
    return sorted(gaps, key=gaps.get)[:n]


def _targets(league: dict, buyer: str, position: str, sellers: list[str]) -> list[dict]:
    """Players at a position on the sellers' teams who would start for the buyer."""
    n = league["rules"]["starters_per_position"][position]
    ours = sorted((p["overall"] for p in league["players"] if p["team_id"] == buyer and p["position"] == position),
                  reverse=True)
    worst_starter = ours[n - 1] if len(ours) >= n else 0
    found = [p for p in league["players"] if p["team_id"] in sellers and p["position"] == position
             and p["overall"] > worst_starter]
    return sorted(found, key=lambda p: -p["overall"])[:TARGETS_TRIED]


def _package(league: dict, buyer: str, seller: str, target: dict, seller_floor: float, needed: float):
    """The buyer's best single player to send for the target: the buyer scores it at least
    `needed`, the seller at least `seller_floor`, and both rosters stay legal."""
    by_id = {p["id"]: p for p in league["players"]}
    best = None
    for p in league["players"]:
        if p["team_id"] != buyer or not _legal(league, buyer, [p["id"]], seller, [target["id"]], by_id):
            continue
        mine, theirs = _scores(league, buyer, [p["id"]], seller, [target["id"]])
        if mine["score"] >= needed and theirs["score"] >= seller_floor:
            key = theirs["score"]  # the most attractive offer the buyer can still win
            if best is None or key > best[0]:
                best = (key, p, mine["score"], theirs["score"])
    return best


def between_weeks(db_file: Path | None = None) -> dict:
    """What the rivals do once a week is over, after the week has advanced. Returns the news."""
    week, seed = _season(db_file)
    deadline = load_league(db_file)["rules"]["trade_deadline_week"]
    rng = random.Random(f"{seed}-rivals-{week}")
    news = []

    # Our offers still open get an answer from the rules (the owner usually got one at once).
    for offer in desk.proposals(None, "open", db_file):
        if offer["from_team_id"] == OUR_TEAM:
            result = answer_by_rules(offer["id"], db_file)
            news.append(f"{_team_name(load_league(db_file), result['team_id'])} answered our offer "
                        f"#{offer['id']}: {result['decision']}.")
    # Rivals take back their offers to us from an earlier week.
    for offer in desk.proposals(OUR_TEAM, "open", db_file):
        if offer["to_team_id"] == OUR_TEAM and offer["week"] < week:
            desk.withdraw(offer["id"], offer["from_team_id"], db_file,
                          reason=f"The offer expired at the end of week {offer['week']}.")
    if week > deadline:
        return {"week": week, "news": news}

    league = load_league(db_file)
    rivals = [t["id"] for t in league["teams"] if t["id"] != OUR_TEAM]

    # One trade between rivals, at most.
    order = rivals[:]
    rng.shuffle(order)
    for buyer in order:
        if rng.random() >= TRY_CHANCE:
            continue
        made = None
        for position in _weakest_positions(league, buyer):
            for target in _targets(league, buyer, position, [t for t in rivals if t != buyer]):
                # Between rivals, both sides need only their margin: a deal both teams like.
                if (found := _package(league, buyer, target["team_id"], target,
                                      difficulty.margin(league, target["team_id"]), difficulty.margin(league, buyer))):
                    made = (target, found)
                    break
            if made:
                break
        if made:
            target, (_, player, _, _) = made
            offered = desk.propose(buyer, [player["id"]], target["team_id"], [target["id"]],
                                   f"{buyer} needs a {target['position']}.", db_file)
            if offered["proposed"]:
                result = desk.respond(offered["proposal"]["id"], target["team_id"], "accept", "Deal.", db_file)
                if result["accepted"]:
                    news.append(f"{_team_name(league, buyer)} traded {player['name']} ({player['position']}) to "
                                f"{_team_name(league, target['team_id'])} for {target['name']} ({target['position']}).")
                    league = load_league(db_file)
                    break

    # One offer to us, at most, and never twice for the same player from the same team.
    asked = {(o["from_team_id"], p["id"]) for o in desk.proposals(OUR_TEAM, "all", db_file)
             if o["to_team_id"] == OUR_TEAM for p in o["receives"]}
    if rng.random() < OFFER_CHANCE:
        order = rivals[:]
        rng.shuffle(order)
        for buyer in order:
            found = None
            for position in _weakest_positions(league, buyer):
                for target in _targets(league, buyer, position, [OUR_TEAM]):
                    if (buyer, target["id"]) in asked:
                        continue  # we've turned him down (or let the offer go) once this season
                    # An offer to us: the rival wants to win it, and it must look worth a look to us.
                    if (found := _package(league, buyer, OUR_TEAM, target, OUR_FLOOR,
                                          asking_margin(league, buyer, db_file) + negotiation.OFFER_PREMIUM)):
                        break
                if found:
                    break
            if found:
                _, player, _, _ = found
                note = (f"{_team_name(league, buyer)} would like {target['name']} for {player['name']} "
                        f"({player['position']}, {player['overall']} overall, ${player['salary']:.2f}M).")
                offered = desk.propose(buyer, [player["id"]], OUR_TEAM, [target["id"]], note, db_file)
                if offered["proposed"]:
                    news.append(f"{_team_name(league, buyer)} made us an offer for {target['name']}.")
                break
    return {"week": week, "news": news}


def _team_name(league: dict, team_id: str) -> str:
    team = next(t for t in league["teams"] if t["id"] == team_id)
    return team["city"]


def news(week: int, db_file: Path | None = None) -> list[str]:
    """Trades between other teams made this week, for the week screen."""
    league = load_league(db_file)
    by_id = {p["id"]: p for p in league["players"]}
    lines = []
    for move in rules.move_log(db_file):
        teams = {p["from_team_id"] for p in move["players"]} | {p["to_team_id"] for p in move["players"]}
        if move["week"] != week or OUR_TEAM in teams:
            continue
        a, b = sorted(teams)
        a_out = [p for p in move["players"] if p["from_team_id"] == a]
        b_out = [p for p in move["players"] if p["from_team_id"] == b]

        def names(ps):
            return ", ".join(f"{p['name']} ({by_id[p['player_id']]['position']})" for p in ps) or "nobody"
        lines.append(f"{_team_name(league, a)} traded {names(a_out)} to {_team_name(league, b)} for {names(b_out)}.")
    return lines
