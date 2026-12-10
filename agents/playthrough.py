"""A scripted owner who plays a whole season through the game's web API (task 5.1).

The same script drives the end-to-end test (tests/test_integration.py, no API key:
the rules answer for every agent) and the season check (season_check.py, with the
model on, to measure what a season costs). It talks to the game only the way the
page does, through ui/server.py's endpoints, so it exercises the whole front office.

What the owner does:
- every week: reads the week screen, answers offers to us (accepting one our GM
  scores at 0 or better, turning down the rest) and plays our game: simmed most
  weeks, called every snap following the coach in week 4, called at key moments
  in the first half of week 5 and simmed from there;
- with the model on: the GM's briefing and the coach's game plan every week, one
  question to the front office in week 2, and an order in week 3 whose first move
  the owner approves and sends;
- week 7: works the trade deadline, approves the first move, vetoes the second
  with a note, lets the rival's GM answer and accepts a counteroffer;
- after week 10: Save & quit, then loads the game again;
- then the playoffs and the season summary.

After every week `check_the_league` holds the league to the standing goals: every
team under the hard cap with a legal roster, the same players as at the start
(none invented, none lost), and standings that agree with the results.
"""

from dataclasses import dataclass, field

from agents import free_agency, league_db

QUESTION = "Where is our roster weakest, and can we afford a player who fixes it?"
ORDER = "Upgrade safety. Stay under $5M a year."
CALL_EVERY_SNAP_WEEK, CALL_KEY_MOMENTS_WEEK = 4, 5
ORDER_WEEK, QUESTION_WEEK, DEADLINE_WEEK, RELOAD_AFTER_WEEK = 3, 2, 7, 10


def describe(entry: tuple) -> str:
    """One line of the owner's log, in words."""
    kind, *rest = entry
    words = {
        "called every snap": lambda week, n: f"Called all {n} of our calls in week {week}, following the coach.",
        "called key moments": lambda week, n: f"Called {n} key moments in week {week}'s first half, then simmed it.",
        "accepted offer": lambda team, done: f"Accepted {team}'s offer{'' if done else ' (it fell through)'}.",
        "rejected offer": lambda team: f"Turned down {team}'s offer.",
        "rival answered": lambda team, decision, by: f"Sent our offer to {team}; their GM answered: {decision}"
                                                     f"{' (by the rules)' if by == 'rules' else ''}.",
        "accepted counter": lambda team, done: f"Accepted {team}'s counteroffer{'' if done else ' (it fell through)'}.",
        "vetoed": lambda team, status: f"Vetoed the GM's move with {team}.",
        "not sent": lambda team, why: f"Approved a move with {team}, but it wasn't sent: {why}",
        "worked the deadline": lambda by, n: f"Worked the trade deadline ({'the GM' if by == 'model' else 'the rules'}"
                                             f"'s search): {n} move{'s' if n != 1 else ''} proposed.",
        "order": lambda text, n: f"Ordered \"{text}\": {n} move{'s' if n != 1 else ''} proposed.",
        "asked": lambda q, who: f"Asked the front office \"{q}\" (the GM asked {', '.join(who or []) or 'nobody'}).",
        "saved and loaded": lambda week: f"Saved and quit after week {week}, then loaded the game again.",
    }
    return words[kind](*rest) if kind in words else str(entry)


class PlaythroughError(AssertionError):
    """The game did something the standing goals don't allow, or an endpoint failed."""


@dataclass
class Playthrough:
    """The owner's season: `client` is a Starlette TestClient on ui.server.app. With a
    `meter` (agents.costs.Meter), each step is labelled so its model calls are counted."""

    client: object
    use_model: bool = False
    meter: object = None
    log: list = field(default_factory=list)
    problems: list = field(default_factory=list)  # model steps that didn't check out (the notes stood in)

    # ---- Talking to the game ----------------------------------------------------------------

    def _label(self, who: str) -> None:
        if self.meter is not None:
            self.meter.label = who

    def get(self, path: str) -> dict:
        return self._ok(self.client.get(path), path)

    def post(self, path: str, body: dict | None = None, who: str = "other") -> dict:
        self._label(who)
        return self._ok(self.client.post(path, json=body or {}), path)

    @staticmethod
    def _ok(response, path: str) -> dict:
        if response.status_code != 200:
            raise PlaythroughError(f"{path}: {response.status_code} {response.json()}")
        return response.json()

    def try_post(self, path: str, who: str, body: dict | None = None) -> dict | None:
        """A model step that may not check out (the briefing, the game plan): note it, carry on."""
        self._label(who)
        response = self.client.post(path, json=body or {})
        if response.status_code != 200:
            self.problems.append((who, response.json().get("error")))
            return None
        return response.json()

    # ---- The standing goals -------------------------------------------------------------------

    def check_the_league(self, players_at_start: set[str]) -> None:
        league = league_db.load_league()
        limits = league["rules"]
        if {p["id"] for p in league["players"]} - free_agency.signed_ids() != players_at_start:  # 7.2
            raise PlaythroughError("a player was invented or lost")
        for team in self.get("/api/teams")["teams"]:
            if team["payroll"] > limits["salary_cap"]:
                raise PlaythroughError(f"{team['id']} is over the hard cap: {team['payroll']}")
            size = sum(p["team_id"] == team["id"] for p in league["players"])
            if not limits["roster_min"] <= size <= limits["roster_max"]:
                raise PlaythroughError(f"{team['id']} has {size} players")
        played = [g for g in self.get("/api/schedule")["games"]
                  if g["home_score"] is not None and g["week"] <= limits["season_games"]]
        for row in self.get("/api/season")["standings"]:
            games = sum(row["team_id"] in (g["home_team_id"], g["away_team_id"]) for g in played)
            if row["wins"] + row["losses"] + row["ties"] != games:
                raise PlaythroughError(f"{row['team_id']}'s record doesn't match its results")

    # ---- The owner's moves --------------------------------------------------------------------

    def play_our_game(self, week: int) -> None:
        if week == CALL_EVERY_SNAP_WEEK:  # every snap, following the coach
            view = self.post("/api/live/start", {"level": "every"})
            calls = 0
            while not view["over"]:
                tip = view["suggestion"]
                if tip["call"] not in {o["call"] for o in view["options"]}:
                    raise PlaythroughError(f"the coach suggested {tip['call']}, which isn't on offer")
                view = self.post("/api/live/call", {"game_id": view["game_id"], "call": tip["call"]})
                calls += 1
            self.log.append(("called every snap", week, calls))
        elif week == CALL_KEY_MOMENTS_WEEK:  # key moments of the first half, then sim
            view = self.post("/api/live/start", {"level": "key"})
            calls = 0
            while not view["over"] and view["situation"]["quarter"] <= 2:
                view = self.post("/api/live/call", {"game_id": view["game_id"], "call": view["suggestion"]["call"]})
                calls += 1
            if not view["over"]:
                self.post("/api/live/sim", {"game_id": view["game_id"]})
            self.log.append(("called key moments", week, calls))
        else:
            self.post("/api/hub/play")

    def answer_offers_to_us(self) -> None:
        for offer in self.get("/api/hub")["offers"]:
            if offer["legal_now"] and not offer.get("clashes") and offer.get("appraisal", {}).get("score", -1) >= 0:
                result = self.post("/api/hub/offer/accept", {"proposal_id": offer["id"], "note": "Good value."})
                self.log.append(("accepted offer", offer["from_team_id"], bool(result["accepted"])))
            else:
                self.post("/api/hub/offer/reject", {"proposal_id": offer["id"], "note": "Not for us."})
                self.log.append(("rejected offer", offer["from_team_id"]))

    def send_and_get_answered(self, move: dict, note: str) -> None:
        """Approve one of the GM's moves; the rival's GM answers it, and a counter is accepted."""
        approved = self.post("/api/hub/move/approve", {"move_id": move["id"], "note": note})
        if not approved["sent"]:
            self.log.append(("not sent", move["team_id"], approved["move"]["owner_note"]))
            return
        answer = self.post("/api/hub/offer/answer", {"proposal_id": approved["move"]["desk_proposal_id"]},
                           who="Rival GM answers")
        self.log.append(("rival answered", move["team_id"], answer["decision"], answer["by"]))
        if answer["decision"] == "counter":
            counter = next(o for o in self.get("/api/hub")["offers"] if o["counter_of"])
            accepted = self.post("/api/hub/offer/accept", {"proposal_id": counter["id"], "note": "Worth it."})
            self.log.append(("accepted counter", move["team_id"], bool(accepted["accepted"])))

    def waiting_moves(self) -> list[dict]:
        return [m for m in self.get("/api/hub")["desk"]["moves"] if m["status"] == "waiting"]

    def give_an_order(self) -> None:
        result = self.try_post("/api/hub/order", "GM orders (Scouting + search)", {"order": ORDER})
        if result is None:
            return
        self.log.append(("order", ORDER, len(result["moves"])))
        if waiting := self.waiting_moves():
            self.send_and_get_answered(waiting[0], "Go get him.")

    def work_the_deadline(self) -> None:
        worked = self.try_post("/api/hub/deadline", "GM deadline (Scouting + search)")
        if worked is None:
            return
        self.log.append(("worked the deadline", worked["by"], len(worked["moves"])))
        waiting = self.waiting_moves()
        if not waiting:
            return
        first, *rest = waiting
        self.send_and_get_answered(first, "Fix the secondary.")
        if rest:
            vetoed = self.post("/api/hub/move/veto", {"move_id": rest[0]["id"], "note": "Too much."})
            self.log.append(("vetoed", rest[0]["team_id"], vetoed["move"]["status"]))

    # ---- The season ------------------------------------------------------------------------------

    def play(self, name: str, seed: int, league: str = "generated", difficulty: str = "normal",
             overwrite: bool = False, on_week=None, after_play=None) -> dict:
        """From New game to the season summary. `on_week(week, hub)` is called as each week
        opens, and `after_play(week)` once its games are played, before moving on."""
        self.post("/api/saves/new", {"name": name, "seed": seed, "league": league, "difficulty": difficulty,
                                     "overwrite": overwrite})
        players = {p["id"] for p in league_db.load_league()["players"]}
        weeks = 0
        while True:
            hub = self.get("/api/hub")
            if hub["season_over"]:
                break
            week = hub["week"]
            weeks += 1
            if weeks > hub["season_games"] + 2:
                raise PlaythroughError("the season never ended")
            if on_week:
                on_week(week, hub)
            ours = hub["this_week"] and not hub["week_played"]
            if self.use_model:
                if not hub["regular_season_over"]:
                    self.try_post("/api/hub/briefing", "GM briefing")
                if ours:
                    self.try_post("/api/hub/gameplan", "Coaching game plan")
                if week == QUESTION_WEEK:
                    answer = self.try_post("/api/hub/ask", "GM answers (and specialists)", {"question": QUESTION})
                    if answer:
                        self.log.append(("asked", QUESTION, answer.get("consulted") or answer.get("specialists")))
                if week == ORDER_WEEK:
                    self.give_an_order()
            if not hub["deadline_passed"]:
                self.answer_offers_to_us()
            if week == DEADLINE_WEEK:
                self.work_the_deadline()
            if hub["this_week"]:
                self.play_our_game(week)
            else:
                self.post("/api/hub/play")  # a playoff round without us
            self.check_the_league(players)
            if after_play:
                after_play(week)
            advanced = self.post("/api/hub/advance")
            self.log.append(("week", week, tuple(advanced["news"])))
            if week == RELOAD_AFTER_WEEK:
                before = self.get("/api/hub")
                self.post("/api/league/default")
                self.post("/api/saves/load", {"name": name})
                after = self.get("/api/hub")
                if (after["week"], after["team"], after["memory"]) != (before["week"], before["team"], before["memory"]):
                    raise PlaythroughError("the game didn't come back the same after Save & quit")
                self.log.append(("saved and loaded", week))
        return {"hub": hub, "season": self.get("/api/season"), "schedule": self.get("/api/schedule"),
                "moves": self.get("/api/moves")["moves"]}
