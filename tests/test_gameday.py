"""Checks for Coaching on game day (task 5.1): the weekly game plan and the suggested
call in Call it. No API key needed: the coach is replaced by a stand-in."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from agents import gameday, league_db, live, saves, season
from agents.simulator import DEFENSE_CALLS, OFFENSE_CALLS, Game


class StandIn:
    """Returns each of `drafts` in turn, and keeps every prompt it was given."""

    def __init__(self, *drafts):
        self.drafts, self.prompts = list(drafts), []

    async def arun(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content=self.drafts.pop(0),
                               metrics=SimpleNamespace(input_tokens=10, output_tokens=5, cost=0.0002))


def plan(*paragraphs, headline="Run inside, guard the deep ball", keys=("Run inside early.", "Keep everything in front.")):
    return gameday.GamePlan(headline=headline, paragraphs=list(paragraphs), keys=list(keys))


# ---- The facts and the notes ----------------------------------------------------------

def test_week_one_facts_come_from_the_simulator(scratch_db):
    known = gameday.facts()
    assert known["week"] == 1 and known["their_record"] == "0-0"
    assert known["their_tendencies"] == {"plays_sampled": 0}  # nothing played yet
    ours, theirs = known["our_offense_matchups"], known["their_offense_matchups"]
    assert len(ours) == len(theirs) == 6
    assert [r["edge"] for r in ours] == sorted((r["edge"] for r in ours), reverse=True)
    # The Herons' planted weakness: their deep passing is the opponent's best matchup.
    assert theirs[0]["against"] == "deep coverage" and theirs[0]["edge"] > 5
    notes = gameday.notes(known)
    assert notes[0].startswith("Lean on:") and "No games played yet" in notes[3]


def test_tendencies_and_injuries_join_once_games_are_played(scratch_db):
    season.play_week()
    season.advance_week()
    known = gameday.facts()
    t = known["their_tendencies"]
    assert t["plays_sampled"] > 40 and len(t["offense"]) == 3 and t["offense"][0].endswith("%")
    assert all(isinstance(i, str) and "more game" in i for i in known["our_injuries"] + known["their_injuries"])
    assert any(n.startswith("Their offense so far") for n in gameday.notes(known))


def test_no_plan_once_our_game_is_played(scratch_db):
    season.play_week()
    assert gameday.facts() is None and gameday.notes(None) == []


# ---- The suggested call --------------------------------------------------------------

def test_every_suggestion_is_a_legal_call_and_changes_nothing(scratch_db):
    """Follow the coach for a whole game: every suggestion is one of the calls on offer,
    and asking for one leaves the replay exactly as it was."""
    view = live.start("every")
    seen = set()
    while not view["over"]:
        tip = view["suggestion"]
        assert tip["call"] in {o["call"] for o in view["options"]} and tip["reason"]
        assert tip["call"] in (OFFENSE_CALLS if view["side"] == "offense" else DEFENSE_CALLS)
        assert live.state(view["game_id"])["suggestion"] == tip  # rebuilt from the save: same advice
        seen.add((view["side"], tip["call"]))
        view = live.call(view["game_id"], tip["call"])
    assert view["suggestion"] is None
    assert {side for side, _ in seen} == {"offense", "defense"}


def test_suggestions_follow_the_situation(scratch_db):
    db = league_db.connect()
    row = db.execute("SELECT * FROM games WHERE week = 1 AND 'HAR' IN (home_team_id, away_team_id)").fetchone()
    game = season.new_game(db, row)
    db.close()
    them = row["away_team_id"] if row["home_team_id"] == "HAR" else row["home_team_id"]

    def at(**kw):
        sit = dict(quarter=1, clock=600, offense="HAR", defense=them, down=1, distance=10, yardline=30,
                   score={"HAR": 0, them: 0}, timeouts={"HAR": 3, them: 3}, clock_running=False)
        sit.update(kw)
        game.situation = lambda: SimpleNamespace(**sit, lead=sit["score"][sit["offense"]] - sit["score"][sit["defense"]],
                                                 late=sit["quarter"] >= 4 and sit["clock"] <= 300)
        return gameday.suggest(game, "HAR")["call"]

    assert at(down=4, distance=8, yardline=30) == "punt"
    assert at(down=4, distance=8, yardline=80) == "field_goal"
    assert at(quarter=4, clock=20, down=1, distance=10, yardline=60, score={"HAR": 14, them: 0},
              timeouts={"HAR": 3, them: 0}) == "kneel"
    assert at(down=3, distance=12, yardline=40) not in ("run_inside", "run_outside")  # 3rd and long: throw
    assert at(offense=them, defense="HAR") in DEFENSE_CALLS


def test_following_the_coach_is_no_worse_than_the_ai(scratch_db):
    """Over seeded games, the coach's calls do about as well as the tuned AI's for us
    (the suggestions are advice, not a cheat code)."""
    db = league_db.connect()
    row = db.execute("SELECT * FROM games WHERE week = 1 AND 'HAR' IN (home_team_id, away_team_id)").fetchone()
    margins = {"ai": [], "coach": []}
    for seed in range(30):
        for who in margins:
            game = season.new_game(db, row)
            game = Game(game.home, game.away, seed=f"coach-{seed}")
            while not game.over:
                tip = gameday.suggest(game, "HAR") if who == "coach" else None
                sit = game.situation()
                if tip and sit.offense == "HAR":
                    game.step(offense_call=tip["call"])
                elif tip:
                    game.step(defense_call=tip["call"])
                else:
                    game.step()
            them = next(t for t in game.score if t != "HAR")
            margins[who].append(game.score["HAR"] - game.score[them])
    db.close()
    ai, coach = (sum(m) / len(m) for m in margins.values())
    assert coach >= ai - 3


# ---- The head coach writes the plan ---------------------------------------------------------

KNOWN = {"our_offense_matchups": [{"play": "run inside", "edge": 3.8}],
         "their_offense_matchups": [{"play": "deep pass", "edge": 9.7}], "their_tendencies": {"plays_sampled": 121}}


def test_a_plan_with_a_made_up_number_goes_back():
    coach = StandIn(plan("Our run inside is +4.5.", "Guard the deep pass at 9.7."),
                    plan("Our run inside is +3.8.", "Guard the deep pass at 9.7."))
    written, attempts = asyncio.run(gameday.write(KNOWN, coach))
    assert written.paragraphs[0] == "Our run inside is +3.8."
    assert "4.5" in coach.prompts[1] and attempts[0]["problem"] == "numbers not in the facts: 4.5"


def test_style_is_checked_too():
    coach = StandIn(plan("A massive edge inside at 3.8.", "Deep pass 9.7."),
                    plan("Run inside at 3.8.", "Guard the deep pass at 9.7."))
    written, attempts = asyncio.run(gameday.write(KNOWN, coach))
    assert attempts[0]["problem"].startswith("style:") and "massive" in coach.prompts[1]
    assert written.paragraphs[0] == "Run inside at 3.8."
    assert gameday.style_problems(plan("One.", "Two.", keys=["A. B.", "C."])) == ["a key has more than one sentence"]


def test_the_plan_is_written_once_and_kept(scratch_db):
    known = gameday.facts()
    edge = known["our_offense_matchups"][0]["edge"]
    coach = StandIn(plan(f"Lean on the {known['our_offense_matchups'][0]['play']} at {edge}.", "Keep the deep ball in front."))
    first = asyncio.run(gameday.this_week(coach))
    assert first["week"] == 1 and first["cost"] == 0.0002 and first["keys"] == ["Run inside early.", "Keep everything in front."]
    assert asyncio.run(gameday.this_week(StandIn())) == first  # kept: no second call


def test_no_plan_is_kept_when_nothing_checks_out(scratch_db):
    coach = StandIn(*[plan("We win by 99.", "Yes.") for _ in range(gameday.ATTEMPTS)])
    with pytest.raises(ValueError, match="didn't check out"):
        asyncio.run(gameday.this_week(coach))
    assert gameday.stored(1) is None


def test_older_saves_get_the_game_plans_table(tmp_path):
    path = tmp_path / "v10.db"
    league_db.build(path)
    with sqlite3.connect(path) as db:
        db.executescript("DROP TABLE game_plans; PRAGMA user_version = 10;")
    db.close()
    assert gameday.stored(1, path) is None
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == league_db.SCHEMA_VERSION == 11
    db.close()


# ---- The game's API ----------------------------------------------------------------------

@pytest.fixture
def client(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DEFAULT_DB_FILE", scratch_db)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    client = TestClient(app)
    client.post("/api/saves/new", json={"name": "plan", "seed": 3})
    return client


def test_the_week_screen_has_the_plan_notes_and_call_it_has_the_coach(client):
    hub = client.get("/api/hub").json()
    assert hub["game_plan"] is None and hub["game_notes"][0].startswith("Lean on:")
    refused = client.post("/api/hub/gameplan", json={})
    assert refused.status_code == 400 and "OPENROUTER_API_KEY" in refused.json()["error"]
    view = client.post("/api/live/start", json={"level": "every"}).json()
    assert view["suggestion"]["call"] in {o["call"] for o in view["options"]}
    assert client.get("/api/hub").json()["game_notes"] == []  # no plan mid-game
