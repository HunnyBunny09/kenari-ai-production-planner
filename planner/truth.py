"""Build the answer key for the message parser.

Every inbox message in a scenario file sits next to the structured event that produced it, so we can grade
the LLM parser automatically: message text -> expected facts.

    python -m planner.truth                 # all scenarios in scenarios/
Writes eval/truth/<scenario>.json"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval" / "truth"


def expected_facts(e):
    """Turn a simulator event into the facts we want the parser to extract (same shape as the parser output)."""
    t = e["type"]
    if t == "breakdown":
        days = sorted(int(d) for d in e["loss"])
        return dict(type="breakdown", station=e["station"], start_day=days[0], end_day=days[-1],
                    loss_min_by_day={str(d): e["loss"][str(d)] for d in days})
    if t == "bom_change":
        return dict(type="bom_change", product=e["product"], effective_day=e["effective_day"],
                    remove_material=e["remove"]["material"], add_material=e["add"]["material"], add_qty=e["add"]["qty"])
    if t == "supplier_delay":
        return dict(type="supplier_delay", supplier=e["supplier"], arrival_from_day=e["arr_from"], arrival_to_day=e["arr_to"],
                    delay_days=e["delay_days"])
    if t == "quality_hold":
        return dict(type="quality_hold", material=e["material"], qty=e["qty"], day=e["day"])
    if t == "yield_drop":
        return dict(type="yield_drop", station=e["station"], product=e.get("product"), scrap_rate=e["scrap"],
                    start_day=min(e["days"]), end_day=max(e["days"]))
    if t == "change_order":
        f = dict(type="change_order", order_id=e["order_id"], cancel=bool(e.get("cancel")))
        if "qty" in e: f["new_qty"] = e["qty"]
        if "due" in e: f["new_due"] = e["due"]
        return f
    if t == "new_order":
        o = e["order"]
        return dict(type="new_order", order_id=o["id"], product=o["product"], qty=o["qty"], due_day=o["due"], rush=bool(o.get("rush")))
    if t == "note":
        return dict(type="other")
    return dict(type=t)


def build(path):
    sc = json.loads(Path(path).read_text())
    items = []
    for e in sorted(sc["events"], key=lambda x: x["announce_day"]):
        m = e.get("message")
        if not m:
            continue
        items.append(dict(event_id=e["id"], announce_day=e["announce_day"], date=sc.get("calendar", {}).get(str(e["announce_day"])),
                          sender=m["from"], channel=m["channel"], text=m["text"], expected=expected_facts(e),
                          hostile=bool(e.get("hostile", False))))
    return dict(scenario=sc["name"], n=len(items), items=items)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for p in sorted((ROOT / "scenarios").glob("*.json")):
        t = build(p)
        (OUT / p.name).write_text(json.dumps(t, indent=1, ensure_ascii=False))
        print(f"{p.name:<22} {t['n']} labelled messages")


if __name__ == "__main__":
    main()
