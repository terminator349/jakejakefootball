"""The season simulator (task 3.1): plays a game one snap at a time.

Plain Python, no model calls. A Game holds the state of play (quarter, clock,
score, possession, down, distance, yard line, timeouts) and runs one snap per
step(). Each snap the offense picks a play and the defense a call; the ratings
of the starters on the field, the matchup between the two calls and a seeded
random number generator decide the result. Every snap goes into a play log,
and player stats add up as the game goes.

Teams the owner isn't coaching call their plays with plain-Python tendencies
(call_offense, call_defense). Those tendencies lean toward plays where the
offense's starters beat the defense's, so a weak unit gets attacked: a team
with poor safeties sees more deep passes. Late in a half they manage the clock:
the hurry-up, timeouts, spikes, a field goal before time runs out, and kneels
to run out a win.

The clock: a snap takes a few seconds off at the whistle. If the clock keeps
running, the huddle and the walk to the line run off before the next snap,
unless a team calls a timeout or the offense spikes the ball.

How sharply a team calls plays is its lineup's play_calling (task 4.5): 1.0 is
the tuning above. Higher leans harder toward the matchups and, on defense, reads
which plays the offense favours and calls against them; lower does less of both.
The difficulty sets it for rival teams (agents/difficulty.py).

Two random streams keep games repeatable: one for the AI's calls and one for
what happens on the field. The same seed gives the same game, and so do the
same seed and the same calls from a person (task G8).

Yard lines count from the offense's own goal line: 0 is its own end zone, 100
the opponent's.
"""

import math
import random
from dataclasses import dataclass, field

QUARTER_SECONDS = 15 * 60
OVERTIME_SECONDS = 10 * 60
MAX_OVERTIMES = 6  # a playoff game plays overtime periods until someone scores, up to this many (G6)
TIMEOUTS_PER_HALF = 3
HOME_EDGE = 0.6  # rating points added to the home side's units
MATCHUP_LEAN = 0.03  # how far a play call leans toward a favourable matchup, per point (x play_calling)
DEFENSE_READ = 0.5   # how far a defense's call leans against the offense's favoured plays, per point of
                     # MATCHUP, x (play_calling - 1): none at 1.0, so normal play calling is as tuned in 3.1

RUNS = ("run_inside", "run_outside")
PASSES = ("pass_short", "pass_deep", "play_action", "screen")
OFFENSE_PLAYS = RUNS + PASSES
FOURTH_DOWN = ("punt", "field_goal")
OFFENSE_CALLS = OFFENSE_PLAYS + FOURTH_DOWN + ("kneel", "spike")
DEFENSE_CALLS = ("base", "blitz", "cover_2", "deep_zone", "run_stuff")

# How each defensive call shifts each play, in rating points (positive helps the offense).
MATCHUP = {
    "run_inside":  {"base": 0, "blitz": 1, "cover_2": 3, "deep_zone": 5, "run_stuff": -7},
    "run_outside": {"base": 0, "blitz": 3, "cover_2": -1, "deep_zone": 4, "run_stuff": -5},
    "pass_short":  {"base": 0, "blitz": 2, "cover_2": -4, "deep_zone": 3, "run_stuff": 5},
    "pass_deep":   {"base": 0, "blitz": 4, "cover_2": -3, "deep_zone": -8, "run_stuff": 6},
    "play_action": {"base": 1, "blitz": -3, "cover_2": 0, "deep_zone": -4, "run_stuff": 8},
    "screen":      {"base": -1, "blitz": 7, "cover_2": 0, "deep_zone": 3, "run_stuff": -2},
}

# Injuries (task 3.2): a small chance that the player central to a play - the ball
# carrier, the quarterback on a sack or scramble, the receiver on a catch, the pass
# rusher or the interceptor - gets hurt and leaves the game. Severity sets how many
# games they go on to miss, starting the week after this one.
INJURY_CHANCE = 0.005
INJURY_SEVERITY = [(0.55, (1, 1)), (0.30, (2, 3)), (0.15, (4, 6))]  # weight, (min, max) games out

# Which offensive unit and which defensive unit meet on each play.
UNITS = {
    "run_inside": ("inside_run", "run_defense"),
    "run_outside": ("outside_run", "run_defense"),
    "pass_short": ("short_pass", "short_coverage"),
    "pass_deep": ("deep_pass", "deep_coverage"),
    "play_action": ("deep_pass", "deep_coverage"),
    "screen": ("screen", "screen_defense"),
}


# ---- Teams ---------------------------------------------------------------

def soften(gap: float, limit: float = 10.0) -> float:
    """Diminishing returns on a mismatch between units: small gaps count almost in
    full, a 17-point gap counts as about 9, and no gap counts for more than 10."""
    return limit * math.tanh(gap / limit)


def _mean(players: list[dict], rating: str) -> float:
    values = [p["overall"] if rating == "overall" else p["ratings"][rating] for p in players]
    return sum(values) / len(values) if values else 50.0


def _healthy(group: list[dict], unavailable: set[str], count: int) -> list[dict]:
    """The best `count` players in `group` who aren't unavailable, best first - unless
    that leaves fewer than `count` (a position with no healthy backup, e.g. K or P),
    in which case availability is ignored so the team always has somebody to put in,
    rather than crashing with nobody at the position."""
    healthy = [p for p in group if p["id"] not in unavailable]
    return (healthy if len(healthy) >= count else group)[:count]


@dataclass
class Lineup:
    """A team's starters and backups by position, best first, and its unit strengths.

    `unavailable` holds the ids of players who can't take the field: hurt before the
    game (task 3.2) or, mid-game, hurt during it. starters() skips them, so the next
    player down the depth chart steps in automatically.
    """

    team_id: str
    depth: dict[str, list[dict]]
    units: dict[str, float] = field(default_factory=dict)
    unavailable: set[str] = field(default_factory=set)
    play_calling: float = 1.0  # how sharply the AI calls this team's plays (4.5); 1.0 is the 3.1 tuning

    def starters(self, position: str, count: int) -> list[dict]:
        return _healthy(self.depth.get(position, []), self.unavailable, count)


def build_lineup(team_id: str, players: list[dict], starters_per_position: dict[str, int],
                 order: dict[str, list[str]] | None = None, unavailable: set[str] = frozenset()) -> Lineup:
    """Depth charts and unit strengths (25-99 scale) from the starters only.

    A position named in `order` (task 3.2's depth_chart table) is taken in that exact
    order as long as it is still exactly this team's current roster there; otherwise,
    and for every other position, players are ordered by overall rating (as get_roster
    lists them). `unavailable` player ids (hurt before the game, from the injuries
    table) are left out of the starters used for unit strength, though they stay in
    `depth` so a backup-of-a-backup can still be found if someone else gets hurt too.
    """
    order = order or {}
    by_id = {p["id"]: p for p in players}

    def ordered(pos: str) -> list[dict]:
        ids = order.get(pos)
        at_position = {p["id"] for p in players if p["position"] == pos}
        if ids is not None and set(ids) == at_position:
            return [by_id[pid] for pid in ids]
        return sorted((p for p in players if p["position"] == pos), key=lambda p: -p["overall"])

    depth = {pos: ordered(pos) for pos in starters_per_position}
    s = {pos: _healthy(depth[pos], unavailable, n) for pos, n in starters_per_position.items()}
    qb, rb, wr, te, ol = s["QB"], s["RB"], s["WR"], s["TE"], s["OL"]
    dl, lb, cb, saf = s["DL"], s["LB"], s["CB"], s["S"]
    receivers = 0.6 * _mean(wr, "route_running") + 0.4 * _mean(wr, "hands")
    units = {
        "inside_run": 0.40 * _mean(rb, "rushing") + 0.10 * _mean(rb, "speed")
                      + 0.35 * _mean(ol, "run_blocking") + 0.10 * _mean(ol, "strength") + 0.05 * _mean(te, "blocking"),
        "outside_run": 0.30 * _mean(rb, "rushing") + 0.25 * _mean(rb, "speed")
                       + 0.30 * _mean(ol, "run_blocking") + 0.15 * _mean(te, "blocking"),
        "short_pass": 0.35 * _mean(qb, "accuracy") + 0.15 * _mean(qb, "decision_making")
                      + 0.35 * receivers + 0.15 * _mean(te, "receiving"),
        "deep_pass": 0.30 * _mean(qb, "arm_strength") + 0.20 * _mean(qb, "accuracy")
                     + 0.35 * _mean(wr, "speed") + 0.15 * _mean(wr, "route_running"),
        "screen": 0.40 * _mean(rb, "receiving") + 0.30 * _mean(rb, "speed") + 0.30 * _mean(ol, "pass_blocking"),
        "pass_block": 0.75 * _mean(ol, "pass_blocking") + 0.15 * _mean(ol, "strength")
                      + 0.10 * _mean(rb, "pass_protection"),
        "run_defense": 0.40 * _mean(dl, "run_defense") + 0.15 * _mean(dl, "strength")
                       + 0.25 * _mean(lb, "run_defense") + 0.20 * _mean(lb, "tackling"),
        "pass_rush": 0.70 * _mean(dl, "pass_rush") + 0.30 * _mean(lb, "pass_rush"),
        "short_coverage": 0.45 * _mean(cb, "coverage") + 0.30 * _mean(lb, "coverage") + 0.25 * _mean(saf, "coverage"),
        "deep_coverage": 0.40 * _mean(cb, "coverage") + 0.10 * _mean(cb, "speed")
                         + 0.40 * _mean(saf, "coverage") + 0.10 * _mean(saf, "speed"),
        "screen_defense": 0.50 * _mean(lb, "tackling") + 0.25 * _mean(lb, "coverage") + 0.25 * _mean(saf, "tackling"),
        "tackling": (_mean(lb, "tackling") + _mean(cb, "tackling") + _mean(saf, "tackling")) / 3,
        "decision": _mean(qb, "decision_making"),
        "mobility": _mean(qb, "mobility"),
        "kick_power": _mean(s["K"], "kick_power"),
        "kick_accuracy": _mean(s["K"], "kick_accuracy"),
        "punt_power": _mean(s["P"], "kick_power"),
    }
    return Lineup(team_id, depth, units, unavailable=set(unavailable))


# ---- Game state ------------------------------------------------------------

@dataclass
class Situation:
    """What a play caller sees before the snap."""

    quarter: int
    clock: int                 # seconds left in the quarter (or overtime)
    offense: str
    defense: str
    down: int
    distance: int
    yardline: int              # from the offense's own goal line
    score: dict[str, int]
    timeouts: dict[str, int]
    clock_running: bool = False  # the last play ended with the clock running

    @property
    def lead(self) -> int:
        """The offense's lead (negative when behind)."""
        return self.score[self.offense] - self.score[self.defense]

    @property
    def late(self) -> bool:
        return self.quarter >= 4 and self.clock <= 5 * 60


def field_goal_distance(yardline: int) -> int:
    return 100 - yardline + 17  # the snap is 7 yards behind the line, plus the end zone


def in_field_goal_range(sit: Situation, offense: Lineup) -> bool:
    return field_goal_distance(sit.yardline) <= 45 + (offense.units["kick_power"] - 60) * 0.5


def hurrying(sit: Situation) -> bool:
    """Whether the offense is racing the clock: the two-minute drill before the half,
    behind late (earlier when two scores down), or tied at the end."""
    if sit.quarter == 2:
        return sit.clock <= 120 and not (sit.clock <= 30 and sit.yardline < 45)
    if sit.quarter >= 4 and sit.lead < 0:
        return sit.clock <= 300 or (sit.lead <= -9 and sit.clock <= 600) or sit.lead <= -17
    return sit.quarter >= 4 and sit.lead == 0 and sit.clock <= 120


def kick_helps(sit: Situation) -> bool:
    """A field goal now is worth it: before the half, or to tie or win at the end."""
    return sit.quarter == 2 or -3 <= sit.lead <= 0


def wants_spike(sit: Situation, offense: Lineup) -> bool:
    """Spike the ball: the clock is running, the offense is in a hurry with no timeouts
    left, and there isn't time to huddle."""
    if not (sit.clock_running and hurrying(sit) and sit.timeouts[sit.offense] == 0 and 3 <= sit.clock <= 25):
        return False
    return sit.down <= 2 or (sit.down == 3 and in_field_goal_range(sit, offense) and kick_helps(sit))


def call_offense(sit: Situation, offense: Lineup, defense: Lineup, rng: random.Random) -> str:
    """The AI's play call for the offense, from the situation and the matchups."""
    lead, late = sit.lead, sit.late
    fg_range, hurry = in_field_goal_range(sit, offense), hurrying(sit)
    timeouts = sit.timeouts[sit.offense]
    # Ahead late: kneel if the defense can't stop the clock in time (about 40 seconds a snap).
    if sit.quarter >= 4 and lead > 0 and sit.clock <= 38 * (4 - sit.down - sit.timeouts[sit.defense]) + 2:
        return "kneel"
    end_of_half = sit.quarter in (2, 4) or sit.quarter >= 5
    if end_of_half and fg_range and kick_helps(sit) and sit.clock <= (8 if timeouts else 14):
        return "field_goal"  # kick while there's still time
    if end_of_half and sit.clock <= 8 and sit.yardline < 80 and (lead <= 0 and sit.quarter >= 4 or sit.yardline >= 45):
        return "pass_deep"  # the last snap: throw it to the end zone
    if sit.quarter == 2 and sit.clock <= 20 and sit.yardline < 45 and not fg_range:
        return "kneel"  # too far away: run out the half
    if sit.down == 4:
        if sit.quarter >= 4 and lead < 0 and (sit.clock <= 300 or hurry):
            if fg_range and (-3 <= lead or (-11 <= lead <= -9 and sit.clock > 120)):
                return "field_goal"  # tie or win it, or make it a one-score game
            if sit.clock <= 300 or sit.yardline >= 50:
                return rng.choice(PASSES[:3]) if sit.distance > 3 else "run_inside"
        if sit.distance <= 1 and 35 <= sit.yardline and rng.random() < 0.45:
            return "run_inside"
        if fg_range:
            return "field_goal"
        if sit.yardline >= 60 and sit.distance <= 3 and rng.random() < 0.5:
            return "pass_short" if sit.distance > 1 else "run_inside"
        return "punt"

    weights = offense_weights(sit, offense, defense)
    plays = list(weights)
    return rng.choices(plays, [weights[p] for p in plays])[0]


def offense_weights(sit: Situation, offense: Lineup, defense: Lineup) -> dict[str, float]:
    """How likely the offense is to call each play from scrimmage (unnormalized)."""
    lead, late = sit.lead, sit.late
    hurry, timeouts = hurrying(sit), sit.timeouts[sit.offense]
    weights = {"run_inside": 0.36, "run_outside": 0.20, "pass_short": 0.24,
               "pass_deep": 0.07, "play_action": 0.08, "screen": 0.06}
    if sit.distance <= 2:
        for p in RUNS:
            weights[p] *= 2.0
        weights["pass_deep"] *= 0.5
    elif sit.distance >= 8:
        for p in PASSES:
            weights[p] *= 1.4
        for p in RUNS:
            weights[p] *= 0.25 if sit.down >= 3 else 0.7
    if sit.down == 1 and sit.distance >= 10:
        weights["play_action"] *= 1.5
    if hurry:
        for p in PASSES:
            weights[p] *= 2.0
        for p in RUNS:
            weights[p] *= 0.4
        if sit.clock <= 30 or (timeouts == 0 and sit.clock <= 90):
            for p in RUNS:  # a run in bounds lets the clock run
                weights[p] = 0.0
            weights["screen"] *= 0.3
    elif late and lead > 0:
        for p in RUNS:
            weights[p] *= 1.8
    if sit.yardline >= 90:
        weights["pass_deep"] = 0.0
        weights["play_action"] *= 1.3
        for p in RUNS:
            weights[p] *= 1.4
    # Lean toward what works against this defense: a weak unit gets attacked.
    for play, (unit, against) in UNITS.items():
        weights[play] *= math.exp(MATCHUP_LEAN * offense.play_calling * soften(offense.units[unit] - defense.units[against]))
    return weights


def call_defense(sit: Situation, defense: Lineup, offense: Lineup, rng: random.Random) -> str:
    """The AI's defensive call."""
    weights = defense_weights(sit, defense, offense)
    calls = list(weights)
    return rng.choices(calls, [weights[c] for c in calls])[0]


def defense_weights(sit: Situation, defense: Lineup, offense: Lineup) -> dict[str, float]:
    """How likely the defense is to make each call (unnormalized). Coaching's suggested
    call (agents/gameday.py) reads these to know what our offense will likely face."""
    if sit.distance <= 2:
        weights = {"base": 0.30, "blitz": 0.15, "cover_2": 0.10, "deep_zone": 0.0, "run_stuff": 0.45}
    elif sit.down >= 3 and sit.distance >= 7:
        weights = {"base": 0.15, "blitz": 0.25, "cover_2": 0.30, "deep_zone": 0.30, "run_stuff": 0.0}
    else:
        weights = {"base": 0.45, "blitz": 0.12, "cover_2": 0.20, "deep_zone": 0.10, "run_stuff": 0.13}
    if sit.late and sit.lead < 0:  # the defense is ahead late: keep everything in front
        weights["deep_zone"] = weights["deep_zone"] * 2 + 0.2
        weights["blitz"] *= 0.5
    if defense.play_calling != 1.0 and sit.down < 4:
        # Read the offense (4.5): favour the calls that do best against the plays it's likely
        # to run here; below 1.0, the reverse.
        likely = offense_weights(sit, offense, defense)
        total = sum(likely.values()) or 1.0
        for call in weights:
            against = -sum(w / total * MATCHUP[play][call] for play, w in likely.items())
            weights[call] *= math.exp(DEFENSE_READ * (defense.play_calling - 1.0) * against)
    return weights


# ---- The game --------------------------------------------------------------

class Game:
    """One game between two lineups. Call step() until over, or play() to the end."""

    def __init__(self, home: Lineup, away: Lineup, seed: str | int, playoff: bool = False):
        self.home, self.away = home, away
        self.playoff = playoff  # no ties: overtime periods go on until someone scores (G6)
        self.teams = {home.team_id: home, away.team_id: away}
        self.field_rng = random.Random(f"field-{seed}")
        self.call_rng = random.Random(f"calls-{seed}")
        # Its own stream, so whether someone gets hurt never shifts the field_rng draws
        # that decide a play's outcome: the 3.1 tuning stays exactly as tuned.
        self.injury_rng = random.Random(f"injury-{seed}")
        self.score = {home.team_id: 0, away.team_id: 0}
        self.timeouts = {home.team_id: TIMEOUTS_PER_HALF, away.team_id: TIMEOUTS_PER_HALF}
        self.quarter, self.clock = 1, QUARTER_SECONDS
        self.plays: list[dict] = []
        self.stats: dict[str, dict[str, int]] = {}
        self.player_team = {p["id"]: team.team_id for team in (home, away)
                            for group in team.depth.values() for p in group}
        self.drive = 0
        self.over = False
        self.clock_running = False
        self.pending = 0   # seconds that run off before the next snap if the clock is running
        self.note = ""     # e.g. a timeout, told in the next play's text
        self.injuries: list[dict] = []
        self._hurt_this_game: set[str] = set()
        # Coin toss: the winner receives; the other team receives after halftime.
        receiver = home.team_id if self.field_rng.random() < 0.5 else away.team_id
        self.second_half_receiver = self._other(receiver)
        self._kickoff(receiving=receiver)

    # -- helpers --
    def _other(self, team_id: str) -> str:
        return self.away.team_id if team_id == self.home.team_id else self.home.team_id

    def situation(self) -> Situation:
        return Situation(self.quarter, self.clock, self.offense, self._other(self.offense), self.down,
                         self.distance, self.yardline, dict(self.score), dict(self.timeouts),
                         self.clock_running)

    def _unit(self, team_id: str, unit: str) -> float:
        return self.teams[team_id].units[unit] + (HOME_EDGE if team_id == self.home.team_id else 0)

    def _stat(self, player: dict, key: str, amount: int = 1) -> None:
        line = self.stats.setdefault(player["id"], {})
        line[key] = line.get(key, 0) + amount

    def _injure(self, player: dict, team_id: str) -> str:
        """A small chance `player` is hurt on this play and leaves the game, recorded in
        self.injuries for the season to save once the game is over. Returns extra play
        text (empty if nothing happened). A player already hurt this game can't be hurt
        again, and `starters()`'s own fallback keeps a position from ever running empty,
        so marking someone unavailable here is always safe."""
        if player["id"] in self._hurt_this_game or self.injury_rng.random() >= INJURY_CHANCE:
            return ""
        self._hurt_this_game.add(player["id"])
        self.teams[team_id].unavailable.add(player["id"])
        roll, cumulative, games_out = self.injury_rng.random(), 0.0, INJURY_SEVERITY[-1][1][1]
        for weight, (low, high) in INJURY_SEVERITY:
            cumulative += weight
            if roll < cumulative:
                games_out = self.injury_rng.randint(low, high)
                break
        self.injuries.append({"player_id": player["id"], "team_id": team_id, "position": player["position"],
                              "games_out": games_out, "n": len(self.plays) + 1})
        return f" {self._name(player)} is injured and leaves the game."

    def _pick(self, team_id: str, positions: dict[str, float], rating: str | None = None) -> dict:
        """A player from the starters at the given positions, weighted, and by a rating if given."""
        lineup, rules = self.teams[team_id], {"WR": 3, "TE": 1, "RB": 1, "QB": 1, "DL": 4, "LB": 3, "CB": 2, "S": 2}
        pool, weights = [], []
        for pos, weight in positions.items():
            for p in lineup.starters(pos, rules.get(pos, 1)):
                pool.append(p)
                weights.append(weight * (math.exp((p["ratings"].get(rating, p["overall"]) - 70) / 12) if rating else 1))
        return self.field_rng.choices(pool, weights)[0]

    def _name(self, player: dict) -> str:
        return player["name"].split()[-1]

    def _spot(self) -> str:
        if self.yardline == 50:
            return "midfield"
        return f"{self.offense} {self.yardline}" if self.yardline < 50 else f"{self._other(self.offense)} {100 - self.yardline}"

    def _log(self, call: str, defense_call: str | None, result: str, yards: int, text: str, before: Situation) -> dict:
        entry = {"n": len(self.plays) + 1, "drive": self.snap_drive, "quarter": before.quarter, "clock": before.clock,
                 "offense": before.offense, "down": before.down, "distance": before.distance,
                 "yardline": before.yardline, "call": call, "defense_call": defense_call, "result": result,
                 "yards": yards, "text": self.note + text, "home_score": self.score[self.home.team_id],
                 "away_score": self.score[self.away.team_id]}
        self.plays.append(entry)
        self.note = ""
        return entry

    # -- possessions --
    def _new_possession(self, team_id: str, yardline: int) -> None:
        self.offense, self.yardline = team_id, max(1, min(99, yardline))
        self.down, self.distance = 1, min(10, 100 - self.yardline)
        self.drive += 1

    def _kickoff(self, receiving: str) -> None:
        if self.field_rng.random() < 0.65:
            start = 25
        else:
            start = int(max(8, min(45, self.field_rng.gauss(24, 7))))
        self._new_possession(receiving, start)

    def _score(self, team_id: str, points: int) -> None:
        self.score[team_id] += points
        if self.quarter >= 5:  # overtime is sudden death
            self.over = True

    def _touchdown(self) -> str:
        team = self.offense
        self._score(team, 6)
        if self.over:
            return ""
        kicker = self.teams[team].starters("K", 1)[0]
        made = self.field_rng.random() < 0.93 + (self.teams[team].units["kick_accuracy"] - 75) * 0.003
        self._stat(kicker, "xp_att")
        if made:
            self._stat(kicker, "xp_made")
            self.score[team] += 1
        self._kickoff(receiving=self._other(team))
        return "" if made else " Extra point no good."

    def _turnover(self, yardline_for_new_offense: int) -> None:
        self._new_possession(self._other(self.offense), yardline_for_new_offense)

    def _safety(self) -> None:
        defense = self._other(self.offense)
        self._score(defense, 2)
        if not self.over:
            self._new_possession(defense, 35)  # free kick after a safety

    # -- clock --
    def _run_clock(self, seconds: int, stops: bool, out_of_bounds: bool = False, snap_time: int | None = None) -> None:
        """Take the snap's own time off the clock. If the clock keeps running, the rest of
        `seconds` (the huddle and the walk to the line) runs off before the next snap."""
        two_minute = self.clock <= 120 and (self.quarter in (2, 4) or self.quarter >= 5)
        if out_of_bounds and (two_minute or (self.quarter == 4 and self.clock <= 300)):
            stops = True
        if snap_time is not None:
            used = snap_time
        else:
            used = self.field_rng.randint(4, 8) if stops else min(seconds, 6)
        self.clock_running, self.pending = not stops, 0 if stops else max(0, seconds - used)
        self.clock -= used
        if self.clock <= 0:
            self._end_of_period()

    def _pre_snap(self, sit: Situation, spike: bool) -> int:
        """Seconds that run off a running clock before the next snap, after any timeout."""
        if not sit.clock_running:
            return 0
        if spike:
            return min(self.field_rng.randint(3, 6), max(0, sit.clock - 1))
        if sit.clock <= 120 and (sit.quarter in (2, 4) or sit.quarter >= 5):
            # The defense stops the clock when it's behind and can still get the ball back:
            # late in a game it can win, or before the half if the offense is backed up.
            if sit.lead > 0 and self.timeouts[sit.defense] and (
                    sit.lead <= 16 if sit.quarter >= 4 else sit.yardline < 40):
                return self._timeout(sit.defense)
            # The offense stops it when it's racing the clock, but not to punt.
            kick = in_field_goal_range(sit, self.teams[sit.offense]) and kick_helps(sit)
            if hurrying(sit) and self.timeouts[sit.offense] and (sit.lead < 0 or sit.clock <= 60) \
                    and (sit.down < 4 or kick):
                return self._timeout(sit.offense)
        if hurrying(sit):
            return self.field_rng.randint(8, 14)
        if sit.quarter >= 4 and sit.lead > 0 and sit.clock <= 300:
            return max(self.pending, self.field_rng.randint(37, 40))  # let the play clock run down
        return self.pending

    def _timeout(self, team_id: str) -> int:
        self.timeouts[team_id] -= 1
        self.note = f"Timeout {team_id}. "
        return 0

    def _end_of_period(self) -> None:
        self.clock_running, self.pending = False, 0
        if self.quarter == 2:
            self.quarter, self.clock = 3, QUARTER_SECONDS
            self.timeouts = {t: TIMEOUTS_PER_HALF for t in self.timeouts}
            self._kickoff(receiving=self.second_half_receiver)
        elif self.quarter == 4:
            if self.score[self.home.team_id] == self.score[self.away.team_id]:
                self.quarter, self.clock = 5, OVERTIME_SECONDS
                self.timeouts = {t: 2 for t in self.timeouts}
                self._kickoff(receiving=self.home.team_id if self.field_rng.random() < 0.5 else self.away.team_id)
            else:
                self.over = True
        elif self.quarter >= 5:
            tied = self.score[self.home.team_id] == self.score[self.away.team_id]
            if self.playoff and tied and self.quarter < 4 + MAX_OVERTIMES:  # another period
                self.quarter, self.clock = self.quarter + 1, OVERTIME_SECONDS
                self.timeouts = {t: 2 for t in self.timeouts}
                self._kickoff(receiving=self.home.team_id if self.field_rng.random() < 0.5 else self.away.team_id)
            else:
                self.over = True  # overtime ran out: a tie (in the playoffs, only after MAX_OVERTIMES)
        else:
            self.quarter, self.clock = self.quarter + 1, QUARTER_SECONDS

    # -- one snap --
    def step(self, offense_call: str | None = None, defense_call: str | None = None) -> dict | None:
        """Run one snap. Calls left as None are made by the AI. Returns the play's log entry,
        or None if time ran out before the snap (the end of the half or the game)."""
        if self.over:
            raise ValueError("The game is over.")
        if offense_call is not None and offense_call not in OFFENSE_CALLS:
            raise ValueError(f"Unknown play {offense_call!r}. Plays: {OFFENSE_CALLS}")
        if defense_call is not None and defense_call not in DEFENSE_CALLS:
            raise ValueError(f"Unknown defensive call {defense_call!r}. Calls: {DEFENSE_CALLS}")
        sit = self.situation()
        if offense_call is None and wants_spike(sit, self.teams[sit.offense]):
            offense_call = "spike"
        runoff = self._pre_snap(sit, offense_call == "spike")
        if runoff >= self.clock > 0:
            quarter, self.clock = self.quarter, 0
            self._end_of_period()
            if quarter in (2, 4) or quarter >= 5:
                return None
        else:
            self.clock -= runoff
        self.clock_running, self.pending = False, 0
        self.snap_drive = self.drive  # a play that ends the drive belongs to it, not the next one
        sit = self.situation()
        offense, defense = self.teams[sit.offense], self.teams[sit.defense]
        call = offense_call or call_offense(sit, offense, defense, self.call_rng)
        if call == "spike":
            qb = offense.starters("QB", 1)[0]
            return self._advance(call, None, 0, sit, f"{self._name(qb)} spikes the ball.", "spike", 1,
                                 stops=True, snap_time=1)
        if call in FOURTH_DOWN or call == "kneel":
            return self._special(call, sit)
        dcall = defense_call or call_defense(sit, defense, offense, self.call_rng)
        unit, against = UNITS[call]
        edge = soften(self._unit(sit.offense, unit) - self._unit(sit.defense, against)) + MATCHUP[call][dcall]
        if call in RUNS:
            return self._run(call, dcall, edge, sit)
        return self._pass(call, dcall, edge, sit)

    def _advance(self, call: str, dcall: str | None, yards: int, sit: Situation, text: str, result: str,
                 seconds: int, stops: bool = False, out_of_bounds: bool = False, snap_time: int | None = None) -> dict:
        """Move the ball, then handle a touchdown, safety, first down or turnover on downs."""
        rng = self.field_rng
        if self.yardline + yards >= 100:
            yards = 100 - self.yardline
            text += self._touchdown()
            entry = self._log(call, dcall, "touchdown", yards, text.replace("{yards}", f"{yards} yards") + " TOUCHDOWN.", sit)
            self._run_clock(rng.randint(5, 9), True)
            return entry
        if self.yardline + yards <= 0:
            self._safety()
            entry = self._log(call, dcall, "safety", yards, text.replace("{yards}", "") + " SAFETY.", sit)
            self._run_clock(rng.randint(5, 9), True)
            return entry
        self.yardline += yards
        if yards >= self.distance:
            self.down, self.distance = 1, min(10, 100 - self.yardline)
            text += " First down."
        elif self.down == 4:
            text += " Turnover on downs."
            self._turnover(100 - self.yardline)
            result = "turnover_on_downs"
            stops = True
        else:
            self.down, self.distance = self.down + 1, self.distance - yards
        entry = self._log(call, dcall, result, yards, text.replace("{yards}", _yards(yards)), sit)
        self._run_clock(seconds, stops, out_of_bounds, snap_time)
        return entry

    def _run(self, call: str, dcall: str, edge: float, sit: Situation) -> dict:
        rng = self.field_rng
        carrier = self.teams[sit.offense].starters("RB", 2)
        runner = carrier[0] if len(carrier) < 2 or rng.random() < 0.82 else carrier[1]
        inside = call == "run_inside"
        yards = rng.gauss((3.9 if inside else 4.1) + 0.08 * edge, 3.0 if inside else 4.6)
        if rng.random() < (0.025 if inside else 0.045) + 0.0015 * edge:
            yards += rng.expovariate(1 / 16)
        yards = max(-4, round(yards))
        self._stat(runner, "rush_att")
        hurt = self._injure(runner, sit.offense)
        if rng.random() < 0.007:
            self._stat(runner, "fumbles_lost")
            spot = self.yardline + max(0, yards)
            text = f"{self._name(runner)} {call.replace('_', ' ')[4:]} run, FUMBLE, recovered by {sit.defense}.{hurt}"
            if spot >= 100:
                spot = 99
            self._turnover(100 - spot)
            entry = self._log(call, dcall, "fumble", yards, text, sit)
            self._run_clock(rng.randint(5, 9), True)
            return entry
        gained = min(yards, 100 - self.yardline)
        self._stat(runner, "rush_yds", gained)
        if self.yardline + yards >= 100:
            self._stat(runner, "rush_td")
        side = "up the middle" if inside else rng.choice(["around left end", "around right end"])
        out_of_bounds = not inside and rng.random() < 0.2
        return self._advance(call, dcall, yards, sit, f"{self._name(runner)} runs {side} for {{yards}}.{hurt}", "run",
                             rng.randint(35, 48), out_of_bounds=out_of_bounds)

    def _pass(self, call: str, dcall: str, edge: float, sit: Situation) -> dict:
        rng = self.field_rng
        offense, defense = self.teams[sit.offense], self.teams[sit.defense]
        qb = offense.starters("QB", 1)[0]
        hold = {"pass_short": 0.6, "pass_deep": 1.4, "play_action": 1.3, "screen": 0.4}[call]
        rush_edge = self._unit(sit.defense, "pass_rush") - self._unit(sit.offense, "pass_block")
        p_sack = (0.055 + 0.003 * rush_edge) * hold * (1.7 if dcall == "blitz" else 1.0)
        p_sack *= 1 - (offense.units["mobility"] - 70) * 0.01
        if rng.random() < max(0.005, p_sack):
            loss = -rng.randint(3, 10)
            rusher = self._pick(sit.defense, {"DL": 1.0, "LB": 0.4 if dcall != "blitz" else 1.0}, "pass_rush")
            self._stat(qb, "sacked")
            self._stat(rusher, "def_sacks")
            hurt = self._injure(qb, sit.offense) + self._injure(rusher, sit.defense)
            return self._advance(call, dcall, loss, sit, f"{self._name(qb)} sacked by {self._name(rusher)} for a loss of "
                                 f"{-loss}.{hurt}", "sack", rng.randint(28, 38))
        if call != "screen" and rng.random() < 0.025 + (offense.units["mobility"] - 70) * 0.002:
            yards = max(-2, round(rng.gauss(5, 4)))
            self._stat(qb, "rush_att")
            self._stat(qb, "rush_yds", min(yards, 100 - self.yardline))
            if self.yardline + yards >= 100:
                self._stat(qb, "rush_td")
            hurt = self._injure(qb, sit.offense)
            return self._advance(call, dcall, yards, sit, f"{self._name(qb)} scrambles for {{yards}}.{hurt}", "run",
                                 rng.randint(28, 38))

        targets = {"pass_short": ({"WR": 1.0, "TE": 0.8, "RB": 0.35}, "route_running"),
                   "pass_deep": ({"WR": 1.0, "TE": 0.25}, "speed"),
                   "play_action": ({"WR": 1.0, "TE": 0.6}, "route_running"),
                   "screen": ({"RB": 1.0, "WR": 0.25}, "speed")}[call]
        target = self._pick(sit.offense, *targets)
        self._stat(qb, "pass_att")
        self._stat(target, "targets")
        decision = offense.units["decision"]
        p_int = {"pass_short": 0.021, "pass_deep": 0.042, "play_action": 0.03, "screen": 0.008}[call]
        p_int *= max(0.4, 1 + (70 - decision) * 0.025) * max(0.4, 1 - edge * 0.02)
        air = {"pass_short": 7, "pass_deep": 24, "play_action": 15, "screen": -1}[call]
        if rng.random() < p_int:
            picker = self._pick(sit.defense, {"CB": 1.0, "S": 1.0 if call != "pass_short" else 0.6,
                                              "LB": 0.5 if call in ("pass_short", "screen") else 0.0}, "coverage")
            self._stat(qb, "int_thrown")
            self._stat(picker, "def_int")
            spot = min(99, self.yardline + max(air, 1))
            back = max(0, round(rng.gauss(8, 8)))
            hurt = self._injure(picker, sit.defense)
            text = f"{self._name(qb)} pass intended for {self._name(target)} INTERCEPTED by {self._name(picker)}.{hurt}"
            self._turnover(100 - spot + back)
            entry = self._log(call, dcall, "interception", 0, text, sit)
            self._run_clock(rng.randint(6, 10), True)
            return entry
        p_comp = {"pass_short": 0.71, "pass_deep": 0.42, "play_action": 0.57, "screen": 0.80}[call] + 0.006 * edge
        if rng.random() >= min(0.92, max(0.15, p_comp)):
            text = f"{self._name(qb)} pass {('short' if call == 'pass_short' else 'deep' if call != 'screen' else 'screen')} " \
                   f"to {self._name(target)} incomplete."
            return self._advance(call, dcall, 0, sit, text, "incomplete", 0, stops=True)

        mean, spread = {"pass_short": (7.8, 3.0), "pass_deep": (27.0, 8.0), "play_action": (16.5, 6.0),
                        "screen": (4.5, 4.0)}[call]
        yards = rng.gauss(mean + 0.08 * edge, spread)
        if rng.random() < 0.035 + 0.0015 * edge + (0.03 if call == "screen" else 0):
            yards += rng.expovariate(1 / 14)
        yards = max(-3 if call == "screen" else 1, round(yards))
        gained = min(yards, 100 - self.yardline)
        self._stat(qb, "pass_cmp")
        self._stat(qb, "pass_yds", gained)
        self._stat(target, "rec")
        self._stat(target, "rec_yds", gained)
        if self.yardline + yards >= 100:
            self._stat(qb, "pass_td")
            self._stat(target, "rec_td")
        out_of_bounds = rng.random() < 0.18
        hurt = self._injure(target, sit.offense)
        return self._advance(call, dcall, yards, sit, f"{self._name(qb)} pass complete to {self._name(target)} "
                             f"for {{yards}}.{hurt}", "complete", rng.randint(35, 48), out_of_bounds=out_of_bounds)

    def _special(self, call: str, sit: Situation) -> dict:
        rng = self.field_rng
        team = self.teams[sit.offense]
        if call == "kneel":
            qb = team.starters("QB", 1)[0]
            return self._advance(call, None, -1 if self.yardline > 1 else 0, sit, f"{self._name(qb)} kneels.",
                                 "kneel", 40, snap_time=2)
        if call == "punt":
            punter = team.starters("P", 1)[0]
            gross = max(25, round(rng.gauss(43 + (team.units["punt_power"] - 70) * 0.3, 5)))
            self._stat(punter, "punts")
            self._stat(punter, "punt_yds", gross)
            if self.yardline + gross >= 100:
                text, start = f"{self._name(punter)} punts {gross} yards. Touchback.", 20
            else:
                back = max(0, round(rng.gauss(8, 6)))
                start = 100 - (self.yardline + gross) + back
                text = f"{self._name(punter)} punts {gross} yards, returned {back}."
            self._turnover(start)
            entry = self._log(call, None, "punt", 0, text, sit)
            self._run_clock(rng.randint(8, 12), True)
            return entry
        # Field goal
        kicker = team.starters("K", 1)[0]
        distance = field_goal_distance(self.yardline)
        reach = 45 + (team.units["kick_power"] - 60) * 0.5
        p_make = 0.99 - max(0, distance - 25) * 0.013 + (team.units["kick_accuracy"] - 75) * 0.006
        if distance > reach:
            p_make *= 0.25
        self._stat(kicker, "fg_att")
        if rng.random() < min(0.99, max(0.02, p_make)):
            self._stat(kicker, "fg_made")
            self._score(sit.offense, 3)
            text = f"{self._name(kicker)} {distance}-yard field goal is GOOD."
            if not self.over:
                self._kickoff(receiving=sit.defense)
            result = "field_goal"
        else:
            text = f"{self._name(kicker)} {distance}-yard field goal is NO GOOD."
            self._turnover(max(20, 100 - (self.yardline - 7)))
            result = "field_goal_missed"
        entry = self._log(call, None, result, 0, text, sit)
        self._run_clock(rng.randint(5, 9), True)
        return entry

    def play(self) -> "Game":
        """Let the AI call everything until the game ends."""
        while not self.over:
            self.step()
        return self

    def player_stats(self) -> list[dict]:
        return [{"player_id": pid, "team_id": self.player_team[pid], **line} for pid, line in self.stats.items()]


def _yards(n: int) -> str:
    if n == 0:
        return "no gain"
    if n < 0:
        return f"a loss of {-n}"
    return f"{n} yard{'s' if n != 1 else ''}"


# ---- Drives ----------------------------------------------------------------

DRIVE_ENDS = {"touchdown", "field_goal", "field_goal_missed", "punt", "interception", "fumble",
              "turnover_on_downs", "safety"}


def _elapsed(quarter: int, clock: int) -> int:
    """Game seconds gone at a moment, counting each overtime period (5, 6, ...) after the fourth quarter."""
    if quarter <= 4:
        return (quarter - 1) * QUARTER_SECONDS + QUARTER_SECONDS - clock
    return 4 * QUARTER_SECONDS + (quarter - 4) * OVERTIME_SECONDS - clock


def _half_ends(quarter: int) -> int:
    return {1: 2, 2: 2, 3: 4, 4: 4}.get(quarter, quarter)  # each overtime period is its own


def drives(plays: list[dict]) -> list[dict]:
    """Group a play log (a Game's plays, or rows of the plays table) into drives.

    A drive starts when the ball changes hands, and at the start of the second half
    and of overtime. Each drive has the team, when and where it started, how many
    snaps it took, the yards gained, the time it used, how it ended and the score after it.
    """
    groups: list[list[dict]] = []
    for play in plays:
        prev = groups[-1][-1] if groups else None
        team = play.get("offense", play.get("offense_team_id"))
        if prev is None or team != prev.get("offense", prev.get("offense_team_id")) \
                or _half_ends(play["quarter"]) != _half_ends(prev["quarter"]):
            groups.append([])
        groups[-1].append(play)

    result, before = [], {"home": 0, "away": 0}
    for i, group in enumerate(groups):
        first, last = group[0], group[-1]
        team = first.get("offense", first.get("offense_team_id"))
        start = _elapsed(first["quarter"], first["clock"])
        half_end = _elapsed(_half_ends(first["quarter"]), 0)
        if i + 1 < len(groups):
            end = min(half_end, _elapsed(groups[i + 1][0]["quarter"], groups[i + 1][0]["clock"]))
        elif last["quarter"] >= 5 and last["result"] in ("touchdown", "field_goal", "safety"):
            end = _elapsed(last["quarter"], last["clock"]) + 5  # a score ends overtime at once
        else:
            end = half_end
        if last["result"] in DRIVE_ENDS:
            how = last["result"]
        else:
            how = "end_of_game" if i + 1 == len(groups) else "end_of_half"
        if how == "touchdown":
            end_line = 100
        elif how == "safety":
            end_line = 0
        elif how in DRIVE_ENDS:
            end_line = last["yardline"]
        else:
            end_line = max(0, min(100, last["yardline"] + last["yards"]))
        snaps = [p for p in group if p["call"] not in FOURTH_DOWN]
        after = {"home": last["home_score"], "away": last["away_score"]}
        result.append({
            "number": i + 1, "team": team, "quarter": first["quarter"], "clock": first["clock"],
            "start_yardline": first["yardline"], "end_yardline": end_line, "plays": len(snaps),
            "yards": sum(p["yards"] for p in snaps if p["result"] != "interception"),
            "seconds": max(0, end - start), "result": how,
            "points_home": after["home"] - before["home"], "points_away": after["away"] - before["away"],
            "home_score": after["home"], "away_score": after["away"],
            "first_play": first["n"], "last_play": last["n"],
        })
        before = after
    return result
