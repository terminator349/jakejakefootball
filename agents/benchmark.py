"""The GM benchmark (task 6.2): is the front office worth listening to?

5.1 measured the coach: following its call on every snap wins 39% of games against
27.5% for the computer's own calls. This measures the GM the same way. Two owners
play the same seeded seasons through the game's web API, and only one listens:

    with the GM   works the trade deadline in every week it's open (7 to 9), approves
                  every move the GM proposes, takes a rival's counteroffer, and
                  accepts the rivals' offers to us that the GM says to take
    alone         never trades: turns down every offer and never works the deadline

Both sim every game (no play calling, so the coach doesn't count), so the only
difference between the two is the trades. Without an API key the GM is the rules'
own search (agents/deadline.rules_search) and the rivals answer by the rules; with a
key the model makes those calls, inside the same limits.

The owner is agents/playthrough.Playthrough with these choices swapped in, so the
league's standing goals are still checked after every week of every season.
"""

from dataclasses import dataclass
from statistics import mean

from agents import deadline
from agents.playthrough import Playthrough


@dataclass
class Season:
    """One season's result for the Herons."""
    seed: int
    take_gm: bool
    wins: int
    losses: int
    ties: int
    points_for: int
    points_against: int
    rank: int
    playoffs: str | None  # the summary's words: "won the championship", ... or None
    trades: int
    cap_space: float

    @property
    def point_difference(self) -> int:
        return self.points_for - self.points_against

    @property
    def made_playoffs(self) -> bool:
        return self.playoffs is not None and "missed" not in self.playoffs

    @property
    def champion(self) -> bool:
        return self.playoffs == "won the championship"


class BenchmarkOwner(Playthrough):
    """The scripted owner, with the GM either listened to (`take_gm`) or ignored."""

    def __init__(self, client, take_gm: bool, use_model: bool = False):
        super().__init__(client, use_model=use_model)
        self.take_gm = take_gm

    def play_our_game(self, week: int) -> None:
        self.post("/api/hub/play")  # sim every game: the trades are the only difference

    def answer_offers_to_us(self) -> None:
        for offer in self.get("/api/hub")["offers"]:
            appraisal = offer.get("appraisal") or {}
            take = (self.take_gm and offer["legal_now"] and not offer.get("clashes")
                    and appraisal.get("score", -99) >= appraisal.get("margin", 99))  # the GM's "I'd take it"
            if take:
                result = self.post("/api/hub/offer/accept", {"proposal_id": offer["id"], "note": "The GM likes it."})
                self.log.append(("accepted offer", offer["from_team_id"], bool(result["accepted"])))
            else:
                self.post("/api/hub/offer/reject", {"proposal_id": offer["id"], "note": "No trades."})
                self.log.append(("rejected offer", offer["from_team_id"]))

    def work_the_deadline(self) -> None:
        pass  # done every open week in `deadline_week` instead of once

    def deadline_week(self, week: int, hub: dict) -> None:
        if not self.take_gm or (hub.get("deadline") or {}).get("phase") not in ("approaching", "deadline_week"):
            return
        worked = self.try_post("/api/hub/deadline", "GM deadline")
        if worked is None:
            return
        self.log.append(("worked the deadline", worked["by"], len(worked["moves"])))
        for move in self.waiting_moves():
            self.send_and_get_answered(move, "The GM's call.")

    def season(self, seed: int, difficulty: str = "normal", league: str = "generated") -> Season:
        name = f"bench-{'gm' if self.take_gm else 'alone'}-{seed}"
        played = self.play(name, seed, league, difficulty, overwrite=True, on_week=self.deadline_week)
        s = played["hub"]["summary"]
        ours = next(r for r in played["season"]["standings"] if r["team_id"] == deadline.OUR_TEAM)
        return Season(seed, self.take_gm, ours["wins"], ours["losses"], ours["ties"], ours["points_for"],
                      ours["points_against"], ours["rank"], s["playoffs"], len(s["trades"]), s["cap"]["cap_space"])


def compare(with_gm: list[Season], alone: list[Season]) -> dict:
    """The two owners side by side, on the same seeds."""
    def line(seasons: list[Season]) -> dict:
        return {"seasons": len(seasons), "wins": round(mean(s.wins for s in seasons), 2),
                "point_difference": round(mean(s.point_difference for s in seasons), 1),
                "rank": round(mean(s.rank for s in seasons), 2),
                "playoffs": round(mean(s.made_playoffs for s in seasons), 3),
                "titles": sum(s.champion for s in seasons),
                "trades": round(mean(s.trades for s in seasons), 2),
                "cap_space": round(mean(s.cap_space for s in seasons), 2)}
    a, b = line(with_gm), line(alone)
    pairs = list(zip(with_gm, alone))
    return {"with_gm": a, "alone": b,
            "wins_gained": round(a["wins"] - b["wins"], 2),
            "seasons_better": sum(x.wins > y.wins for x, y in pairs),
            "seasons_worse": sum(x.wins < y.wins for x, y in pairs)}
