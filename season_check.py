"""The season check (task 5.1): play one whole season with the front office's agents
on, and measure what it costs in model calls, tokens and dollars.

    python season_check.py                         # a season on seed 11, saved as saves/season-check.db
    python season_check.py --name demo-backup --transcript "private/Backup season.md"
    python season_check.py --no-model              # the same owner with the rules only (free; what the tests run)

The owner is the script in agents/playthrough.py, the same one tests/test_integration.py
runs without a key: the GM's briefing and Coaching's game plan every week, one question
to the front office, one order, the trade deadline worked with the rival GMs answering,
two games called with Coaching's suggestions, and the playoffs. Every model call is
counted at the OpenAI client (agents/costs.py) and grouped by who made it; the totals
are checked against the costs the save itself keeps and, when OpenRouter answers,
against the key's own spend.

The save is kept, so the season can be loaded in the game afterwards: every week,
box score and replay is there. With --transcript the season is also written out week
by week, as the backup for the live demo (task 5.2).
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from starlette.testclient import TestClient  # noqa: E402

from agents import briefing, costs, game_loop, gameday, league_db, saves  # noqa: E402
from agents.playthrough import Playthrough, describe  # noqa: E402


def key_spend() -> float | None:
    """What OpenRouter says this key has spent so far, in $; None if it can't be read."""
    key = os.getenv("OPENROUTER_API_KEY")
    if not key:
        return None
    try:
        import httpx
        response = httpx.get("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"},
                             timeout=20)
        return float(response.json()["data"]["usage"])
    except Exception:  # the check is a cross-check; the season doesn't depend on it
        return None


class Transcript:
    """The season week by week, as the owner saw it: for the demo's backup (5.2)."""

    def __init__(self):
        self.lines: list[str] = []
        self.notes: list[str] = []

    def week(self, week: int, hub: dict) -> None:
        team = hub["team"]
        title = hub["playoff_round"] or f"Week {week}"
        standing = f", {game_loop._ordinal(team['rank'])} of {team['teams']}" if week > 1 else ""
        self.lines += ["", f"## {title}: Herons {team['record']}{standing}",
                       f"Cap space ${team['cap_space']:.1f}M, {team['roster_size']} players."]
        if hub["this_week"]:
            opp = hub["this_week"]["opponent"]
            self.lines.append(f"This week: {'' if hub['this_week']['home'] else 'at '}{opp['city']} {opp['name']} "
                              f"({opp['record']}).")
        self.lines += [f"- {n}" for n in hub["news"]]
        self.notes = hub.get("game_notes") or []

    def after_play(self, week: int, client: TestClient, owner: Playthrough, log_from: int) -> None:
        if b := briefing.stored(week):
            self.lines += ["", f"**GM's briefing: {b['headline']}**", *[f"> {p}" for p in b["paragraphs"]],
                           f"> Watching: {b['watch']}"]
        if p := gameday.stored(week):
            self.lines += ["", f"**Coach's game plan: {p['headline']}**", *[f"> {x}" for x in p["paragraphs"]],
                           *[f"> - {k}" for k in p["keys"]]]
        elif self.notes:
            self.lines += ["", "**Coach's matchup notes**", *[f"- {n}" for n in self.notes]]
        if done := [e for e in owner.log[log_from:] if e[0] != "week"]:
            self.lines += ["", "The owner:", *[f"- {describe(e)}" for e in done]]
        self.lines += ["", "Results:"]
        for g in client.get("/api/season").json()["games"]:
            if g["home_score"] is not None:
                self.lines.append(f"- {g['away_team_id']} {g['away_score']} at {g['home_team_id']} {g['home_score']}")

    def summary(self, owner: Playthrough, played: dict) -> None:
        s = played["hub"]["summary"]
        c = s["cap"]
        self.lines += ["", "## The season summary",
                       f"{s['team']}: {s['record']}, {s['standing']}; {s['points_for']} points for, "
                       f"{s['points_against']} against. Playoffs: we {s['playoffs']}. "
                       f"Champion: {s['champion']['city']} {s['champion']['name']}.",
                       f"Final payroll ${c['payroll']}M, ${c['cap_space']}M under the ${c['hard_cap']:.0f}M hard cap.",
                       "", "Our trades:", *([f"- {t}" for t in s["trades"]] or ["- none"])]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--name", default="season-check", help="the save to create in saves/ (replaced if it exists)")
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--league", default="generated", choices=["generated", "real"])
    parser.add_argument("--difficulty", default="normal", choices=["easy", "normal", "hard"])
    parser.add_argument("--no-model", action="store_true", help="play with the rules only, as without a key")
    parser.add_argument("--transcript", type=Path, help="write the season week by week to this Markdown file")
    parser.add_argument("--json", type=Path, help="write every model call and the totals to this JSON file")
    args = parser.parse_args()

    use_model = not args.no_model
    if args.no_model:
        os.environ.pop("OPENROUTER_API_KEY", None)
    elif not os.getenv("OPENROUTER_API_KEY"):
        print("No OPENROUTER_API_KEY in .env: run with --no-model, or add the key.")
        return 2

    from ui.server import app  # after the key is settled: the server reads it per request
    client = TestClient(app)
    transcript = Transcript()
    owner = Playthrough(client, use_model=use_model)
    spent_before = key_spend() if use_model else None
    started = time.perf_counter()
    marks = {"log": 0}

    def on_week(week, hub):
        transcript.week(week, hub)
        marks["log"] = len(owner.log)
        print(f"[{time.perf_counter() - started:6.0f}s] week {week}: Herons {hub['team']['record']}", flush=True)

    def after_play(week):
        transcript.after_play(week, client, owner, marks["log"])

    # One event loop for the whole season, as the real server has (without `with`, the test
    # client starts a new loop per request, and the model clients cached by earlier requests
    # are left on closed ones).
    with client, costs.Meter() as meter:
        owner.meter = meter
        played = owner.play(args.name, args.seed, args.league, args.difficulty, overwrite=True, on_week=on_week,
                             after_play=after_play)
    transcript.summary(owner, played)
    seconds = time.perf_counter() - started
    spent_after = key_spend() if use_model else None

    rows = costs.by_label(meter.calls)
    saved = costs.saved_costs(saves.SAVES_DIR / f"{args.name}.db")
    s = played["hub"]["summary"]
    print()
    print(f"Season played in {seconds / 60:.1f} minutes: {s['record']}, {s['standing']}, we {s['playoffs']}.")
    print(f"Saved as saves/{args.name}.db (load it in the game to see every week).")
    print()
    print(costs.table(rows) if rows else "No model calls (rules only).")
    if rows:
        total = rows[-1]
        print()
        print(f"Per regular-season week: ${total['cost'] / 17:.4f}; per model call: ${total['cost'] / total['calls']:.5f}.")
        print(f"The save's own record of its costs: {json.dumps(saved)} "
              f"(${costs.saved_total(saved):.4f}, Scouting's being part of the orders'; "
              f"rival GMs' replies and parse retries aren't kept there).")
        if spent_before is not None and spent_after is not None:
            print(f"OpenRouter says this key spent ${spent_after - spent_before:.4f} during the season.")
    if owner.problems:
        print()
        print("Steps where the model's work didn't check out (the plain notes stood in):")
        for who, error in owner.problems:
            print(f"  {who}: {error}")

    if args.transcript:
        args.transcript.parent.mkdir(parents=True, exist_ok=True)
        head = [f"# Backup season: seed {args.seed}, {args.league} league, {args.difficulty}",
                f"Played by season_check.py in {seconds / 60:.1f} minutes; save: saves/{args.name}.db.",
                "", "| Who | Calls | Input tokens | Output tokens | Cost |", "|---|---:|---:|---:|---:|",
                *[f"| {r['label']} | {r['calls']} | {r['input_tokens']:,} | {r['output_tokens']:,} | ${r['cost']:.4f} |"
                  for r in rows]]
        args.transcript.write_text("\n".join(head + transcript.lines) + "\n", encoding="utf-8")
        print(f"\nTranscript written to {args.transcript}")
    if args.json:
        args.json.write_text(json.dumps({"seconds": seconds, "calls": meter.calls, "by_label": rows, "saved": saved,
                                         "key_spend": None if spent_before is None or spent_after is None
                                         else spent_after - spent_before,
                                         "problems": owner.problems, "summary": s}, indent=2), encoding="utf-8")
    league_db.DB_FILE = league_db.DEFAULT_DB_FILE
    return 0


if __name__ == "__main__":
    sys.exit(main())
