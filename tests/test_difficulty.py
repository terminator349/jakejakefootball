"""Checks for difficulty levels (task 4.5): kept in the save, the rivals' trade
margins, and how sharply rival teams call plays. No API key needed."""

import importlib.util
import random
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agents import difficulty, league_db, negotiation, rivals, rules, saves, season
from agents import trade_desk as desk
from agents.simulator import MATCHUP, Situation, call_defense, offense_weights


@pytest.fixture
def saves_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DB_FILE", league_db.DB_FILE)  # load_game changes it; put it back after
    return tmp_path / "saves"


@pytest.fixture
def league_at(tmp_path, monkeypatch):
    """A scratch league at a given difficulty, used in place of data/league.db."""
    def build(level: str) -> Path:
        db_file = tmp_path / f"{level}.db"
        league_db.build(db_file, difficulty=level)
        monkeypatch.setattr(league_db, "DB_FILE", db_file)
        return db_file
    return build


# ---- Kept in the save -----------------------------------------------------------------

def test_the_levels_agree_everywhere():
    assert list(difficulty.LEVELS) == ["easy", "normal", "hard"]
    assert negotiation.MARGINS["easy"] < negotiation.MARGINS["normal"] < negotiation.MARGINS["hard"]
    assert difficulty.PLAY_CALLING["easy"] < difficulty.PLAY_CALLING["normal"] == 1.0 < difficulty.PLAY_CALLING["hard"]
    with pytest.raises(ValueError):
        difficulty.check("nightmare")


def test_a_save_keeps_its_difficulty(league_at, tmp_path):
    hard = league_at("hard")
    assert league_db.difficulty(hard) == "hard" and league_db.load_league(hard)["difficulty"] == "hard"
    league_db.build(tmp_path / "plain.db")
    assert league_db.difficulty(tmp_path / "plain.db") == "normal"
    with pytest.raises(ValueError):
        league_db.build(tmp_path / "x.db", difficulty="nightmare")


def test_a_save_from_before_4_5_is_normal(tmp_path):
    db_file = tmp_path / "old.db"
    league_db.build(db_file, difficulty="hard")
    db = league_db.connect(db_file)
    with db:
        db.execute("DELETE FROM settings WHERE key = 'difficulty'")
    db.close()
    assert league_db.difficulty(db_file) == "normal" and league_db.load_league(db_file)["difficulty"] == "normal"


def test_new_game_takes_a_difficulty(saves_dir):
    saves.new_game("tough", season_seed=1, difficulty="hard")
    saves.new_game("gentle", season_seed=1, difficulty="easy", league="real")
    by_name = {s["name"]: (s["difficulty"], s["league"]) for s in saves.list_saves()}
    assert by_name == {"tough": ("hard", "generated"), "gentle": ("easy", "real")}
    with pytest.raises(ValueError):
        saves.new_game("nope", difficulty="nightmare")


# ---- Trades: the rivals' margin, never ours -------------------------------------------------

@pytest.mark.parametrize("level", ["easy", "normal", "hard"])
def test_rivals_need_their_levels_margin_and_we_always_need_normals(league_at, level):
    league_at(level)
    result = desk.evaluate(rules.Trade("HAR", ["HAR-18"], "SUM", ["SUM-44"]))
    assert result["teams"]["SUM"]["appraisal"]["margin"] == negotiation.MARGINS[level]
    assert result["teams"]["HAR"]["appraisal"]["margin"] == negotiation.MARGINS["normal"]
    league = league_db.load_league()
    assert difficulty.margin(league, "SUM") == negotiation.MARGINS[level]
    assert difficulty.margin(league, "HAR") == negotiation.MARGINS["normal"]


def test_a_hard_rival_wants_more_before_it_takes_a_deal(league_at):
    """The same offer: an easy rival takes it when a hard one would counter."""
    scores = {}
    for level in ("easy", "hard"):
        league_at(level)
        league = league_db.load_league()
        their_side = desk._side(league, "SUM", ["SUM-44"], ["HAR-18"])
        scores[level] = difficulty.appraise(league, their_side)
    assert scores["easy"]["score"] == scores["hard"]["score"]
    assert scores["easy"]["margin"] < scores["hard"]["margin"]
    # Counteroffers must clear the rival's margin too, so a hard rival asks for at least as much.
    league_at("hard")
    hard = rivals.counter_options(league_db.load_league(), "HAR", ["HAR-18"], "SUM", ["SUM-44"])
    assert all(o["rival_score"] >= negotiation.MARGINS["hard"] for o in hard)


def test_the_appraise_script_uses_the_loaded_games_difficulty(saves_dir):
    path = Path(__file__).parent.parent / "skills" / "negotiation" / "scripts" / "appraise.py"
    spec = importlib.util.spec_from_file_location("appraise_45", path)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.loaded_difficulty() == "normal"
    saves.new_game("tough", season_seed=1, difficulty="hard")
    saves.load_game("tough")
    assert script.loaded_difficulty() == "hard"
    saves.use_default()


# ---- Play calling: rival teams only -------------------------------------------------------

def _lineups(level: str, league_at):
    db = league_db.connect(league_at(level))
    try:
        return season._lineup(db, "HAR", 1), season._lineup(db, "SUM", 1)
    finally:
        db.close()


@pytest.mark.parametrize("level", ["easy", "normal", "hard"])
def test_rival_teams_call_plays_at_their_level_and_we_dont_change(league_at, level):
    har, sum_ = _lineups(level, league_at)
    assert har.play_calling == 1.0
    assert sum_.play_calling == difficulty.PLAY_CALLING[level]


def _situation(offense="SUM", defense="HAR", down=2, distance=6):
    return Situation(quarter=2, clock=500, offense=offense, defense=defense, down=down, distance=distance,
                     yardline=40, score={"HAR": 7, "SUM": 7}, timeouts={"HAR": 3, "SUM": 3})


def test_a_sharper_offense_attacks_our_weakest_unit_more(league_at):
    """The Herons' safeties are the league's weakest, so deep passes work against us:
    a hard rival throws deep more often than a normal one, and an easy one less."""
    share = {}
    for level in ("easy", "normal", "hard"):
        har, sum_ = _lineups(level, league_at)
        weights = offense_weights(_situation(), sum_, har)
        share[level] = weights["pass_deep"] / sum(weights.values())
    assert share["easy"] < share["normal"] < share["hard"]


def test_a_sharper_defense_reads_our_plays(league_at):
    """Against the plays our offense favours here, a hard rival's calls give us less
    on average than a normal rival's, and an easy rival's give us more."""
    edge = {}
    for level in ("easy", "normal", "hard"):
        har, sum_ = _lineups(level, league_at)
        sit = _situation(offense="HAR", defense="SUM")
        likely = offense_weights(sit, har, sum_)
        total = sum(likely.values())
        rng = random.Random(4)
        calls = [call_defense(sit, sum_, har, rng) for _ in range(3000)]
        edge[level] = sum(sum(w / total * MATCHUP[p][c] for p, w in likely.items()) for c in calls) / len(calls)
    assert edge["hard"] < edge["normal"] < edge["easy"]


# ---- The game page -----------------------------------------------------------------------

def test_the_game_page_starts_a_hard_game(scratch_db, tmp_path, monkeypatch):
    from ui.server import app
    monkeypatch.setattr(saves, "SAVES_DIR", tmp_path / "saves")
    monkeypatch.setattr(league_db, "DB_FILE", league_db.DB_FILE)
    client = TestClient(app)
    assert client.post("/api/saves/new", json={"name": "tough", "seed": "2", "difficulty": "hard"}).json() == \
        {"loaded": "tough"}
    assert client.get("/api/hub").json()["difficulty"] == "hard"
    assert client.get("/api/saves").json()["saves"][0]["difficulty"] == "hard"
    assert client.post("/api/saves/new", json={"name": "bad", "difficulty": "nightmare"}).status_code == 400
    client.post("/api/league/default", json={})
