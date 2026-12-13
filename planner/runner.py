"""Play a whole scenario with a policy and print the score.

    python -m planner.runner practice1.json --policy baseline
    python -m planner.runner practice1.json practice2.json --policy baseline --save

Uses the in-process simulator (LocalClient) by default; add --url http://127.0.0.1:8090 for a live server."""
import argparse
import json
import time
from pathlib import Path

from .client import HttpClient, LocalClient

RESULTS = Path(__file__).resolve().parent.parent / "eval" / "results"


def get_policy(name, master, scenario=None, client=None):
    if name == "baseline":
        from .policies.baseline import BaselinePolicy
        return BaselinePolicy(master)
    if name.startswith("engine"):
        from .engine.facts import NoFacts, TruthFacts
        from .policies.engine import EnginePolicy
        src = name.split("-", 1)[1] if "-" in name else "truth"
        if src == "truth":
            fp = TruthFacts(scenario)
        elif src == "nofacts":
            fp = NoFacts()
        elif src == "llm":
            from .ai.parser import LLMFacts
            fp = LLMFacts()
            fp.bind(master)
        else:
            raise ValueError(src)
        return EnginePolicy(master, fp, client=client, explain=(src == "llm"))
    raise ValueError(f"unknown policy {name}")


def run(scenario, policy="baseline", client=None, verbose=False):
    client = client or LocalClient()
    client.reset(scenario)
    master = client.master()
    pol = get_policy(policy, master, scenario, client) if isinstance(policy, str) else policy
    days, t0 = [], time.perf_counter()
    while True:
        b = client.briefing()
        if b["finished"]:
            break
        t = time.perf_counter()
        plan = pol.plan(b)
        plan_ms = (time.perf_counter() - t) * 1000
        res = client.submit(plan)
        days.append(dict(day=b["day"], plan_ms=round(plan_ms, 1), cost_so_far=res.get("cost_so_far"),
                         n_runs=len(plan.get("runs", [])), n_buys=len(plan.get("purchases", [])),
                         warnings=res.get("warnings", [])))
        if verbose:
            print(f"day {b['day']:>2}  cost so far RM {res.get('cost_so_far'):>10,.2f}  plan {plan_ms:6.1f} ms")
    rep = client.report()
    store = getattr(getattr(pol, "facts", None), "store", None)
    srcs = {}
    if store:
        for r in store.values():
            srcs[r["source"]] = srcs.get(r["source"], 0) + 1
    return dict(scenario=scenario, policy=getattr(pol, "name", str(policy)), report=rep, days=days,
                policy_log=getattr(pol, "log", []), parser_sources=srcs,
                wall_s=round(time.perf_counter() - t0, 2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="+")
    ap.add_argument("--policy", default="baseline")
    ap.add_argument("--url")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    client = HttpClient(a.url) if a.url else LocalClient()
    for sc in a.scenarios:
        out = run(sc, a.policy, client, a.verbose)
        r = out["report"]
        print(f"{sc:<22} {out['policy']:<10} total RM {r['total_cost']:>10,.2f}  on-time {r['kpi']['on_time_pct']:5.1f}%  "
              f"late RM {r['cost']['late_penalty']:>9,.0f}  shortages {r['kpi']['shortage_events']:>3}  ({out['wall_s']} s)")
        if a.save:
            RESULTS.mkdir(parents=True, exist_ok=True)
            (RESULTS / f"{out['policy']}_{Path(sc).stem}.json").write_text(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
