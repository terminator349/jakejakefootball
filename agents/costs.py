"""What the front office's model calls cost (task 5.1).

Every agent in the project reaches its model through the OpenAI client's chat
completions (Agno's OpenRouter model is an OpenAI-compatible client), so the
`Meter` wraps that one call and records each one: who was working (a label the
caller sets), the model, input and output tokens, the cost OpenRouter reports
and how long it took. Nothing about the agents changes; the meter only listens.

`saved_costs()` reads what the save itself recorded (the briefings, game plans,
orders, scouting reports and the GM's answers each keep their cost), so a season
check can compare the two.
"""

import time
from collections import defaultdict
from pathlib import Path

from agents import league_db

# Tables whose rows keep what their model calls cost, and who made them.
SAVED = {"briefings": "GM briefing", "game_plans": "Coaching game plan", "orders": "GM orders and deadline",
         "scouting_reports": "Scouting", "gm_answers": "GM answers"}


class Meter:
    """Records every chat completion made while it's active. Set `label` to say who's working.

        with Meter() as meter:
            meter.label = "briefing"
            ...
        meter.calls  # one dict per model call
    """

    def __init__(self):
        self.label = "other"
        self.calls: list[dict] = []
        self._undo = []

    def _record(self, kwargs: dict, response, started: float) -> None:
        usage = getattr(response, "usage", None)
        self.calls.append({"label": self.label, "model": kwargs.get("model") or getattr(response, "model", None),
                           "input_tokens": getattr(usage, "prompt_tokens", None) or 0,
                           "output_tokens": getattr(usage, "completion_tokens", None) or 0,
                           "cost": getattr(usage, "cost", None),
                           "seconds": round(time.perf_counter() - started, 2)})

    def __enter__(self):
        from openai.resources.chat.completions import AsyncCompletions, Completions
        meter = self
        original_async, original_sync = AsyncCompletions.create, Completions.create

        async def create_async(self, *args, **kwargs):
            started = time.perf_counter()
            response = await original_async(self, *args, **kwargs)
            if not kwargs.get("stream"):
                meter._record(kwargs, response, started)
            return response

        def create_sync(self, *args, **kwargs):
            started = time.perf_counter()
            response = original_sync(self, *args, **kwargs)
            if not kwargs.get("stream"):
                meter._record(kwargs, response, started)
            return response

        AsyncCompletions.create, Completions.create = create_async, create_sync
        self._undo = [(AsyncCompletions, "create", original_async), (Completions, "create", original_sync)]
        return self

    def __exit__(self, *exc):
        for owner, name, original in self._undo:
            setattr(owner, name, original)
        self._undo = []
        return False


def by_label(calls: list[dict]) -> list[dict]:
    """The calls grouped by who made them, most expensive first, with a total row last."""
    groups: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0,
                                                   "cost": 0.0, "seconds": 0.0})
    for call in calls:
        for key in (call["label"], "Total"):
            g = groups[key]
            g["calls"] += 1
            g["input_tokens"] += call["input_tokens"]
            g["output_tokens"] += call["output_tokens"]
            g["cost"] += call["cost"] or 0.0
            g["seconds"] += call["seconds"]
    rows = [{"label": k, **v} for k, v in groups.items() if k != "Total"]
    rows.sort(key=lambda r: -r["cost"])
    return rows + ([{"label": "Total", **groups["Total"]}] if calls else [])


# Scouting's report for an order keeps its own cost, but the order's cost already includes
# it (the scouts' usage is added to the order's), so it is left out of the save's total.
INCLUDED_IN_ORDERS = {"Scouting"}


def saved_total(saved: dict[str, float]) -> float:
    """The save's own record of what it spent, each call counted once."""
    return round(sum(v for label, v in saved.items() if label not in INCLUDED_IN_ORDERS), 6)


def saved_costs(db_file: Path | None = None) -> dict[str, float]:
    """What the save recorded its model calls cost, by table (see saved_total for the sum)."""
    db = league_db.connect(db_file)
    try:
        return {label: round(db.execute(f"SELECT COALESCE(SUM(cost), 0) FROM {table}").fetchone()[0], 6)
                for table, label in SAVED.items()}
    finally:
        db.close()


def table(rows: list[dict]) -> str:
    """The grouped calls as a plain-text table."""
    lines = [f"{'Who':28} {'Calls':>5} {'Input tok':>10} {'Output tok':>10} {'Cost $':>9} {'Seconds':>8}"]
    for r in rows:
        lines.append(f"{r['label']:28} {r['calls']:>5} {r['input_tokens']:>10,} {r['output_tokens']:>10,} "
                     f"{r['cost']:>9.4f} {r['seconds']:>8.0f}")
    return "\n".join(lines)
