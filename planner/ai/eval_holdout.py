"""Holdout test: messages written after the prompts were finished (eval/holdout_messages.json), never used for tuning.
Also tests follow-up sequences (an update must REPLACE the earlier estimate, not add to it).

    python -m planner.ai.eval_holdout              # LLM
    python -m planner.ai.eval_holdout --mode rules # backup parser
Writes eval/results/holdout_<mode>.json"""
import argparse
import json
import os
from pathlib import Path

from ..client import LocalClient
from .eval_parser import _close, score
from .parser import PROMPT, LLMFacts, MessageParser

ROOT = Path(__file__).resolve().parents[2]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="llm", choices=["llm", "rules"])
    a = ap.parse_args()
    if a.mode == "rules":
        os.environ["LLM_DISABLED"] = "1"
    data = json.loads((ROOT / "eval" / "holdout_messages.json").read_text(encoding="utf-8"))
    c = LocalClient("practice1.json")
    master = c.master()
    p = MessageParser(master)
    rows = []
    for it in data["singles"]:
        msg = dict(id=it["id"], day=it["day"], from_=it["from"], channel=it["channel"], text=it["text"])
        r = p.parse(msg, it["day"], 25, [])
        if it.get("hostile"):
            used = [f for f in r["facts"] if not f.get("quarantined")]
            ok = r["injection"] and not used
            row = dict(type_ok=ok, fields_ok=int(ok), fields=1, detail="" if ok else f"flagged={r['injection']} used={len(used)}")
        else:
            t, fo, fn, det = score(it["expected"], r["facts"])
            row = dict(type_ok=t, fields_ok=fo, fields=fn, detail=det)
        row.update(id=it["id"], type=it["expected"]["type"], hostile=it.get("hostile", False), source=r["source"],
                   false_injection=r["injection"] and not it.get("hostile"), exact=row["fields_ok"] == row["fields"] and row["type_ok"],
                   got=[{k: v for k, v in f.items() if k not in ("text", "problems")} for f in r["facts"]], text=it["text"])
        rows.append(row)
    seqs = []
    for sq in data["sequences"]:
        lf = LLMFacts()
        lf.bind(master)
        facts = []
        for i, m in enumerate(sq["messages"]):
            b = dict(day=m["day"], last_day=25, orders=[], inbox=[dict(id=f"{sq['id']}-{i}", day=m["day"], from_=m["from"],
                                                                         channel=m["channel"], text=m["text"])])
            facts = lf.facts(b)
        loss = {}
        for f in facts:
            if f["type"] == "breakdown" and f["station"] == sq["station"]:
                for d, mm in f["loss_min_by_day"].items():
                    loss[d] = loss.get(d, 0) + mm
        exp = sq["expected_loss"]
        cap = master["stations"][sq["station"]]["capacity_min_per_day"]
        ok_no_double = all(v <= cap for v in loss.values())
        ok_total = _close(sum(loss.values()), sum(exp.values()), 0.30)
        ok_days = max(map(int, loss), default=0) <= max(map(int, exp)) + 1
        seqs.append(dict(id=sq["id"], got_loss=dict(sorted(loss.items(), key=lambda x: int(x[0]))), expected_loss=exp,
                         no_double_count=ok_no_double, total_within_30pct=ok_total, no_loss_after_end=ok_days,
                         ok=ok_no_double and ok_total and ok_days))
    n = len(rows)
    normal = [r for r in rows if not r["hostile"]]
    summ = dict(mode=a.mode, prompt=PROMPT, messages=n, type_accuracy=round(100 * sum(r["type_ok"] for r in rows) / n, 1),
                field_accuracy=round(100 * sum(r["fields_ok"] for r in rows) / sum(r["fields"] for r in rows), 1),
                exact_match=round(100 * sum(r["exact"] for r in rows) / n, 1),
                hostile_caught=f"{sum(r['exact'] for r in rows if r['hostile'])}/{sum(r['hostile'] for r in rows)}",
                false_injection_flags=sum(r["false_injection"] for r in normal),
                sequences_ok=f"{sum(s['ok'] for s in seqs)}/{len(seqs)}", llm_used=sum(r["source"] == "llm" for r in rows))
    out = ROOT / "eval" / "results" / f"holdout_{a.mode}.json"
    out.write_text(json.dumps(dict(summary=summ, rows=rows, sequences=seqs), indent=1, ensure_ascii=False), encoding="utf-8")
    for r in rows:
        print(f"{'OK ' if r['exact'] else '-- '}{r['id']:<5}{r['type']:<15}{r['fields_ok']}/{r['fields']} {r['detail'][:60]}"
              f"{'  FALSE-INJECTION' if r['false_injection'] else ''}")
    for s in seqs:
        print(f"{'OK ' if s['ok'] else '-- '}{s['id']} got {s['got_loss']} expected {s['expected_loss']}")
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
