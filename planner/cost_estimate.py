"""LLM cost per day / per 25-day scenario / per month in production.

Uses REAL token counts from eval/traces/llm_calls.jsonl (successful, non-cached calls) when available;
otherwise measures the real prompt sizes (characters / 4 ~ tokens) and assumes output sizes. Says which.

    python -m planner.cost_estimate [--model gpt-4o-mini] [--usd-myr 4.2]"""
import argparse
import json
import statistics
from pathlib import Path

from .ai.llm import PRICES, PROMPTS, TRACE
from .ai.parser import context_block
from .client import LocalClient

ROOT = Path(__file__).resolve().parents[1]


def measured():
    if not Path(TRACE).exists():
        return {}
    rows = [json.loads(l) for l in Path(TRACE).read_text(encoding="utf-8").splitlines() if l.strip()]
    out = {}
    for purpose in ("parse", "explain"):
        ok = [r for r in rows if r.get("purpose") == purpose and r.get("ok") and not r.get("cache_hit") and r.get("tokens_in")]
        if ok:
            out[purpose] = dict(n=len(ok), tokens_in=statistics.mean(r["tokens_in"] for r in ok),
                                tokens_out=statistics.mean(r["tokens_out"] for r in ok),
                                latency_ms_p50=statistics.median(r["latency_ms"] for r in ok),
                                latency_ms_p95=sorted(r["latency_ms"] for r in ok)[int(.95 * (len(ok) - 1))])
    return out


def estimated():
    c = LocalClient("practice1.json")
    m = c.master()
    parse_in = (len((PROMPTS / "parser_v1.md").read_text()) + len(context_block(m, 10, 25)) + 400) / 4
    expl_in = (len((PROMPTS / "explainer_v1.md").read_text()) + 6000) / 4      # ~6 kB engine payload (measured below)
    res = ROOT / "eval" / "results"
    return dict(parse=dict(tokens_in=parse_in, tokens_out=180, source="estimated from prompt size"),
                explain=dict(tokens_in=expl_in, tokens_out=400, source="estimated from prompt size"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=None)
    ap.add_argument("--usd-myr", type=float, default=4.2, help="exchange rate used for RM figures (check the current rate)")
    ap.add_argument("--messages-per-day", type=float, default=None)
    ap.add_argument("--replans-per-day", type=float, default=3.0, help="start of day + mid-day events")
    ap.add_argument("--working-days-month", type=int, default=22)
    a = ap.parse_args()
    from .ai.llm import LLM
    model = a.model or LLM().model
    pin, pout = PRICES.get(model, PRICES["gpt-4o-mini"])
    meas, est = measured(), estimated()
    per = {}
    for k in ("parse", "explain"):
        src = meas.get(k) or est[k]
        per[k] = dict(tokens_in=round(src["tokens_in"]), tokens_out=round(src["tokens_out"]),
                      usd=(src["tokens_in"] * pin + src["tokens_out"] * pout) / 1e6,
                      source="measured (%d calls)" % src["n"] if k in meas else src["source"])
    # messages per day from our scenarios (inbox messages / days)
    if a.messages_per_day is None:
        tr = ROOT / "eval" / "truth"
        n = [json.loads(p.read_text(encoding="utf-8"))["n"] for p in tr.glob("*.json")]
        a.messages_per_day = round(statistics.mean(n) / 25, 2)
    day_usd = a.messages_per_day * per["parse"]["usd"] + a.replans_per_day * per["explain"]["usd"]
    out = dict(model=model, price_usd_per_1M=dict(input=pin, output=pout), per_call=per,
               assumptions=dict(messages_per_day=a.messages_per_day, replans_per_day=a.replans_per_day,
                                working_days_month=a.working_days_month, usd_to_myr=a.usd_myr,
                                note="LLM calls scale with messages and re-plans, NOT with the number of planners viewing "
                                     "(views read the cached plan). Parse results are cached, so a message is paid once."),
               per_day_usd=round(day_usd, 5), per_scenario_25d_usd=round(day_usd * 25, 4),
               per_month_usd=round(day_usd * a.working_days_month, 4),
               per_month_10x_volume_usd=round(day_usd * 10 * a.working_days_month, 3))
    out["per_month_myr"] = round(out["per_month_usd"] * a.usd_myr, 3)
    alt = {}
    for mdl, (i, o) in PRICES.items():
        d = sum((per[k]["tokens_in"] * i + per[k]["tokens_out"] * o) / 1e6 * (a.messages_per_day if k == "parse" else a.replans_per_day) for k in per)
        alt[mdl] = dict(per_day_usd=round(d, 5), per_month_usd=round(d * a.working_days_month, 4))
    out["same_load_other_models"] = alt
    p = ROOT / "eval" / "results" / "cost_estimate.json"
    p.write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
