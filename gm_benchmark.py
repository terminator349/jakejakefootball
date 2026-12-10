"""The GM benchmark (task 6.2): seeded seasons with the GM listened to, and the same
seasons with no trades at all. See agents/benchmark.py for what each owner does.

    python gm_benchmark.py                      # 20 seasons each way, rules only (free)
    python gm_benchmark.py --seasons 40 --json bench.json
    python gm_benchmark.py --model --seasons 3  # the model makes the GM's and rivals' calls (costs money)

The saves are made in a temporary folder and thrown away.
"""

import argparse
import json
import os
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from starlette.testclient import TestClient  # noqa: E402

from agents import benchmark, saves  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seasons", type=int, default=20)
    parser.add_argument("--first-seed", type=int, default=1)
    parser.add_argument("--difficulty", default="normal", choices=["easy", "normal", "hard"])
    parser.add_argument("--league", default="generated", choices=["generated", "real"])
    parser.add_argument("--model", action="store_true", help="let the model make the GM's and rivals' calls")
    parser.add_argument("--json", type=Path, help="write every season and the comparison to this file")
    args = parser.parse_args()
    if not args.model:
        os.environ.pop("OPENROUTER_API_KEY", None)
    elif not os.getenv("OPENROUTER_API_KEY"):
        print("No OPENROUTER_API_KEY in .env: run without --model, or add the key.")
        return 2

    from ui.server import app
    started = time.perf_counter()
    results = {True: [], False: []}
    with tempfile.TemporaryDirectory() as tmp, TestClient(app) as client:
        saves.SAVES_DIR = Path(tmp)
        for seed in range(args.first_seed, args.first_seed + args.seasons):
            for take_gm in (True, False):
                owner = benchmark.BenchmarkOwner(client, take_gm, use_model=args.model)
                s = owner.season(seed, args.difficulty, args.league)
                results[take_gm].append(s)
            gm, alone = results[True][-1], results[False][-1]
            print(f"[{time.perf_counter() - started:6.0f}s] seed {seed}: with the GM {gm.wins}-{gm.losses}"
                  f" ({gm.trades} trades), alone {alone.wins}-{alone.losses}", flush=True)
        client.post("/api/league/default")

    out = benchmark.compare(results[True], results[False])
    a, b = out["with_gm"], out["alone"]
    print()
    print(f"{args.seasons} seasons each way ({args.difficulty}, {'model' if args.model else 'rules only'}):")
    print(f"  {'':14}{'wins':>7}{'pt diff':>9}{'rank':>7}{'playoffs':>10}{'titles':>8}{'trades':>8}{'cap space':>11}")
    for label, row in (("with the GM", a), ("alone", b)):
        print(f"  {label:14}{row['wins']:>7}{row['point_difference']:>+9}{row['rank']:>7}{row['playoffs']:>10.0%}"
              f"{row['titles']:>8}{row['trades']:>8}{row['cap_space']:>10.1f}M")
    print(f"\nListening to the GM: {out['wins_gained']:+} wins a season; better in {out['seasons_better']} "
          f"seasons, worse in {out['seasons_worse']}, the same in "
          f"{args.seasons - out['seasons_better'] - out['seasons_worse']}.")
    if args.json:
        args.json.write_text(json.dumps({"args": vars(args) | {"json": str(args.json)}, "comparison": out,
                                         "seasons": [asdict(s) for s in results[True] + results[False]]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
