"""End-to-end checks (task 5.1): the scripted owner in agents/playthrough.py plays a
whole season through the game's web API, the way the page does, and the league's
standing goals are checked after every week. No API key needed: the rules answer
for every agent, as they do in the game without one. (season_check.py runs the same
script with the model on, to measure what a season costs.)

After every week: every team under the hard cap with a legal roster, the same 288
players in the league (none invented, none lost), and standings that agree with the
results. At the end: the summary agrees with the standings, the bracket and the move
log; the front office remembers the owner's decisions; the same seed and the same
owner give exactly the same season.
"""

import asyncio
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from agents import costs, league_db, rules, saves
from agents.playthrough import Playthrough, PlaythroughError

SEED = 12  # 7.2 changed seed 11: its deadline offers one move, and the script needs two to veto one


@pytest.fixture
def client(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DEFAULT_DB_FILE", scratch_db)
    monkeypatch.setattr(league_db, "DB_FILE", league_db.DB_FILE)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return TestClient(app)


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def test_a_scripted_season_from_new_game_to_the_summary(client):
    owner = Playthrough(client)
    with costs.Meter() as meter:
        played = owner.play("full-season", SEED)
    hub, summary, log = played["hub"], played["hub"]["summary"], owner.log
    kinds = [entry[0] for entry in log]

    # The owner did everything the script says, through the game's own endpoints.
    assert 18 <= kinds.count("week") <= 19  # 17 weeks, then one or two playoff rounds
    assert {"called every snap", "called key moments", "saved and loaded", "worked the deadline",
            "rival answered", "vetoed"} <= set(kinds)
    assert next(e for e in log if e[0] == "worked the deadline")[1] == "rules"
    # After the deadline the desk is closed.
    assert any("trade deadline has passed" in line for entry in log if entry[0] == "week" for line in entry[2])
    closed = client.post("/api/hub/deadline", json={})
    assert closed.status_code == 400 and "Trades closed after week 9" in closed.json()["error"]
    assert all(m["status"] != "waiting" for m in hub["desk"]["moves"])

    # The summary agrees with the standings, the bracket and the move log.
    ours = next(r for r in played["season"]["standings"] if r["team_id"] == "HAR")
    assert summary["record"].startswith(f"{ours['wins']}-{ours['losses']}")
    assert summary["standing"] == f"{_ordinal(ours['rank'])} of 6"
    assert (summary["points_for"], summary["points_against"]) == (ours["points_for"], ours["points_against"])
    our_trades = [m for m in played["moves"]
                  if "HAR" in {p["from_team_id"] for p in m["players"]} | {p["to_team_id"] for p in m["players"]}]
    assert len(summary["trades"]) == len(our_trades) >= 1
    assert summary["cap"]["under_the_cap"] and summary["cap"]["payroll"] <= summary["cap"]["hard_cap"]
    assert summary["champion"] and summary["playoffs"] and summary["leaders"]
    final = [g for g in played["schedule"]["games"] if g["week"] == 19]
    assert len(final) == 1 and final[0]["home_score"] != final[0]["away_score"]  # no ties in the playoffs

    # The front office remembers the season: the deadline order, the decisions and the owner's notes.
    assert {"order", "approved", "vetoed"} <= {item["kind"] for item in hub["memory"]}
    assert "Too much." in str(hub["memory"])

    # Without a key no model ran: nothing was called and nothing was spent.
    assert meter.calls == [] and owner.problems == []
    assert set(costs.saved_costs().values()) == {0}

    # And it's over: nothing more to play.
    assert "season is over" in client.post("/api/hub/play", json={}).json()["error"]


def test_the_same_seed_and_the_same_owner_give_the_same_season(client):
    first, second = Playthrough(client), Playthrough(client)
    a, b = first.play("first", SEED), second.play("second", SEED)
    assert first.log == second.log
    assert a["schedule"] == b["schedule"] and a["hub"]["summary"] == b["hub"]["summary"]
    assert [m["players"] for m in a["moves"]] == [m["players"] for m in b["moves"]]


def test_the_checks_catch_a_broken_league(client):
    """check_the_league isn't a formality: a team pushed over the cap behind the game's
    back is caught, and so is a player who wasn't there at the start."""
    owner = Playthrough(client)
    owner.post("/api/saves/new", {"name": "broken", "seed": SEED})
    players = {p["id"] for p in league_db.load_league()["players"]}
    owner.check_the_league(players)
    with pytest.raises(PlaythroughError, match="invented or lost"):
        owner.check_the_league(players | {"HAR-99"})
    db = league_db.connect()
    with db:
        db.execute("UPDATE contracts SET salary = salary + 50 WHERE player_id = 'HAR-01'")
    db.close()
    with pytest.raises(PlaythroughError, match="over the hard cap"):
        owner.check_the_league(players)


def test_an_illegal_move_is_refused_and_changes_nothing(client):
    """The League Office's rules hold through the game's own API: a trade that breaks the
    hard cap is refused with the rule it broke."""
    client.post("/api/saves/new", json={"name": "illegal", "seed": SEED})
    league = league_db.load_league()
    richest = max((p for p in league["players"] if p["team_id"] == "SUM"), key=lambda p: p["salary"])
    trade = {"team_a": "HAR", "a_sends": ["HAR-48"], "team_b": "SUM", "b_sends": [richest["id"]]}
    refused = client.post("/api/trade/make", json=trade)
    assert refused.status_code == 400 and any(v["rule"] == "hard_cap" for v in refused.json()["violations"])
    assert league_db.load_league()["players"] == league["players"]
    assert not rules.check_trade(rules.Trade("HAR", ["HAR-48"], "SUM", [richest["id"]]))["legal"]


# ---- The cost meter ---------------------------------------------------------------------------

def test_the_meter_counts_every_chat_completion_by_who_made_it(monkeypatch):
    """The meter wraps the OpenAI client's chat completions, which every agent's model
    goes through; here the network call itself is replaced."""
    from openai.resources.chat.completions import AsyncCompletions

    async def fake_create(self, *args, **kwargs):
        return SimpleNamespace(model=kwargs["model"],
                               usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=200, cost=0.0005))

    monkeypatch.setattr(AsyncCompletions, "create", fake_create)
    completions = AsyncCompletions.__new__(AsyncCompletions)
    with costs.Meter() as meter:
        meter.label = "GM briefing"
        asyncio.run(completions.create(model="deepseek", messages=[]))
        meter.label = "Coaching game plan"
        asyncio.run(completions.create(model="deepseek", messages=[]))
        asyncio.run(completions.create(model="deepseek", messages=[]))
    assert AsyncCompletions.create is fake_create  # put back as it was
    rows = {r["label"]: r for r in costs.by_label(meter.calls)}
    assert rows["Coaching game plan"]["calls"] == 2 and rows["Coaching game plan"]["input_tokens"] == 2000
    assert rows["Total"]["calls"] == 3 and round(rows["Total"]["cost"], 4) == 0.0015
    assert list(rows)[-1] == "Total" and "Coaching game plan" in costs.table(list(rows.values()))


def test_the_saves_total_counts_scoutings_cost_once():
    # An order's cost already includes its scouts', so the save's total leaves Scouting out.
    saved = {"GM briefing": 0.02, "GM orders and deadline": 0.03, "Scouting": 0.01, "GM answers": 0.04}
    assert costs.saved_total(saved) == 0.09
