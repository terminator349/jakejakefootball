"""Difficulty: easy, normal or hard (task 4.5), chosen at New game and kept in the save.

It sets how shrewd the five rival front offices are, in two ways, and never
touches the Herons (our GM and our play calling stay the same at every level):

    trades        the margin a rival needs to win a trade by before it says yes
                  (agents/negotiation.MARGINS): easy -0.5, normal +0.25, hard +1.0.
                  Lower means rivals take deals that are a little worse for them.
    play calling  how sharply a rival team calls plays (agents/simulator): its offense
                  leans toward plays that attack our weakest units, and its defense
                  reads which plays our offense favours and calls against them.
                  PLAY_CALLING scales both: 1.0 on normal, 2.5 on hard, and -0.5
                  on easy, where rivals lean into the matchups that favour us and
                  call the defenses our plays beat.

Normal is the game as it was before 4.5, exactly: the same margins and the same
calls, so a seeded season plays the same.

Measured on 1,000 games of the Herons against the rivals (generated league, week 1
rosters), the Herons win 38% on easy, 30% on normal and 24% on hard, scoring about
the same but allowing 24.2, 26.7 and 28.6 points a game. Trades come on top.
"""

from agents import negotiation

LEVELS = {
    "easy": "Easy: rival GMs take slightly worse trades and rival teams call weaker plays.",
    "normal": "Normal: rival GMs want to win every trade a little.",
    "hard": "Hard: rival GMs drive harder bargains and rival teams attack your weak spots and read your plays.",
}
DEFAULT = "normal"

# How sharply a team calls plays: 1.0 is the tuned play calling of task 3.1.
PLAY_CALLING = {"easy": -0.5, "normal": 1.0, "hard": 2.5}

assert set(LEVELS) == set(negotiation.MARGINS) == set(PLAY_CALLING)


def check(level: str) -> str:
    if level not in LEVELS:
        raise ValueError(f"Unknown difficulty {level!r}. Valid: {list(LEVELS)}")
    return level


def for_team(level: str, team_id: str, our_team: str) -> str:
    """The level a team plays at: rivals at the save's difficulty, the Herons always at normal."""
    return DEFAULT if team_id == our_team else level


def margin(league: dict, team_id: str) -> float:
    """What `team_id` needs a trade to score before it accepts, in this league."""
    return negotiation.margin(for_team(league.get("difficulty", DEFAULT), team_id, league["our_team"]))


def appraise(league: dict, side: dict) -> dict:
    """negotiation.appraise for the team whose side it is, at that team's level."""
    return negotiation.appraise(side, for_team(league.get("difficulty", DEFAULT), side["team_id"], league["our_team"]))


def play_calling(level: str, team_id: str, our_team: str) -> float:
    return PLAY_CALLING[for_team(level, team_id, our_team)]
