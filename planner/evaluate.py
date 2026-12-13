"""Full evaluation: every scenario x every policy, plus parser accuracy and LLM cost from traces.

    python -m planner.evaluate                       # all scenarios, all policies (LLM if available)
    python -m planner.evaluate --policies engine-llm --scenarios custom_heavy.json
Writes eval/results/eval_<policy>_<scenario>.json and eval/results/summary.json (merged across runs)."""
import argparse
import json
import statistics
import time
from pathlib import Path

from .client import LocalClient
from .runner import run

ROOT = Path(__file__).resolve().parents[1]
RES = ROOT / "eval" / "results"
SCEN = ["practice1.json", "practice2.json", "custom_heavy.json", "custom_ecn.json", "custom_hostile.json"]
POL = ["baseline", "engine-nofacts", "engine-truth", "engine-llm"]


def one(sc, pol, client):
    t0 = time.perf_counter()
    out = run(sc, pol, client)
    r = out["report"]
    ms = [d["plan_ms"] for d in out["days"]]
    log = out.get("policy_log", [])
    rec = dict(scenario=Path(sc).stem, policy=pol, total_cost=r["total_cost"], cost=r["cost"],
               on_time_pct=r["kpi"]["on_time_pct"], late_days=r["kpi"]["late_days"], shortage_events=r["kpi"]["shortage_events"],
               shortage_units=r["kpi"]["shortage_units"], orders=r["kpi"]["orders_total"], open_at_end=r["kpi"]["open_orders"],
               plan_ms_p50=round(statistics.median(ms), 1), plan_ms_p95=round(sorted(ms)[int(.95 * (len(ms) - 1))], 1),
               plan_ms_max=round(max(ms), 1), fallbacks=sum(1 for x in log if x.get("fallback")),
               explainer_llm_days=sum(1 for x in log if x.get("explainer") == "llm"),
               hallucination_days=sum(1 for x in log if x.get("hallucinations")),
               parser_sources=out.get("parser_sources", {}), wall_s=round(time.perf_counter() - t0, 1))
    pol_obj = out.get("_policy")
    (RES / f"eval_{pol}_{rec['scenario']}.json").write_text(json.dumps(dict(rec, days=out["days"], policy_log=log), indent=1))
    return rec


def merge_summary(recs):
    p = RES / "summary.json"
    cur = json.loads(p.read_text()) if p.exists() else {}
    for r in recs:
        cur[f"{r['policy']}|{r['scenario']}"] = r
    p.write_text(json.dumps(cur, indent=1))
    return cur


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", nargs="*", default=SCEN)
    ap.add_argument("--policies", nargs="*", default=POL)
    a = ap.parse_args()
    c = LocalClient()
    recs = []
    for pol in a.policies:
        for sc in a.scenarios:
            rec = one(sc, pol, c)
            recs.append(rec)
            print(f"{rec['policy']:<15}{rec['scenario']:<16} RM {rec['total_cost']:>10,.0f}  on-time {rec['on_time_pct']:5.1f}%  "
                  f"late RM {rec['cost']['late_penalty']:>8,.0f}  exp RM {rec['cost']['expedite']:>7,.0f}  obsolete RM {rec['cost']['obsolete']:>6,.0f}  "
                  f"short {rec['shortage_events']:>3}  plan p95 {rec['plan_ms_p95']:>6} ms", flush=True)
    merge_summary(recs)


if __name__ == "__main__":
    main()
