"""Every plan passes here before it reaches the simulator - whether it came from the engine, a fallback, or a human edit.
Hard rules are enforced (bad items are removed or trimmed); each correction is reported as an issue."""
import math
from collections import defaultdict

MAX_PURCHASE_QTY = 100_000
MAX_PURCHASE_VALUE = 250_000   # RM, per line - above this the line is blocked and needs a human


def validate(plan, master, briefing):
    issues = []
    clean = dict(day=briefing["day"], runs=[], overtime={}, purchases=[])
    if plan.get("day") not in (None, briefing["day"]):
        issues.append(f"plan day {plan.get('day')} != current day {briefing['day']}; corrected")
    orders = {o["id"]: o for o in briefing["orders"]}
    started = defaultdict(int)
    for r in plan.get("runs", []) or []:
        try:
            oid, s, q = str(r["order"]), str(r["station"]), int(r["qty"])
        except (KeyError, TypeError, ValueError):
            issues.append(f"malformed run removed: {r}")
            continue
        o = orders.get(oid)
        if not o:
            issues.append(f"run for unknown/closed order {oid} removed")
            continue
        route = list(master["products"][o["product"]]["routing_min_per_unit"])
        if s not in route:
            issues.append(f"{oid} ({o['product']}) does not use {s}; run removed")
            continue
        if q <= 0 or q > 100_000:
            issues.append(f"run {oid}/{s} has invalid qty {q}; removed")
            continue
        if s == route[0]:
            limit = math.ceil(o["qty"] * 1.15) - o["wip"][s] - started[oid]
            if q > limit:
                issues.append(f"{oid}: start qty {q} above 115% limit, trimmed to {max(limit, 0)}")
                q = limit
            if q <= 0:
                continue
            started[oid] += q
        clean["runs"].append(dict(order=oid, station=s, qty=q))
    for s, v in (plan.get("overtime") or {}).items():
        try:
            v = int(v)
        except (TypeError, ValueError):
            issues.append(f"overtime {s}: invalid value {v}; removed")
            continue
        if s not in master["stations"] or v <= 0:
            continue
        if v > master["overtime"]["max_min_per_station_per_day"]:
            issues.append(f"overtime {s} {v} min above max; capped")
            v = master["overtime"]["max_min_per_station_per_day"]
        clean["overtime"][s] = v
    for p in plan.get("purchases", []) or []:
        m, sup = p.get("material"), p.get("supplier")
        mi = master["materials"].get(m)
        if not mi:
            issues.append(f"purchase of unknown material {m} removed")
            continue
        opt = next((o for o in mi["supplier_options"] if o["supplier"] == sup), None)
        if not opt:
            issues.append(f"{sup} does not supply {m}; purchase removed")
            continue
        try:
            q = int(p.get("qty", 0))
        except (TypeError, ValueError):
            q = 0
        if q <= 0 or q > MAX_PURCHASE_QTY:
            issues.append(f"purchase {m} qty {q} outside 1..{MAX_PURCHASE_QTY}; removed")
            continue
        value = q * mi["unit_cost"] * opt["price_factor"] * (1.5 if p.get("expedite") else 1)
        if value > MAX_PURCHASE_VALUE:
            issues.append(f"purchase {m} worth RM {value:,.0f} exceeds RM {MAX_PURCHASE_VALUE:,} limit; blocked for human approval")
            continue
        clean["purchases"].append(dict(material=m, supplier=sup, qty=q, expedite=bool(p.get("expedite"))))
    return clean, issues


def dry_run_check(client, plan):
    """Ask the simulator to test the plan without committing. Returns (ok, result, notes)."""
    try:
        res = client.submit(plan, dry_run=True)
    except Exception as e:  # noqa: BLE001 - any failure means we cannot trust this plan
        return False, None, [f"dry run failed: {e}"]
    notes = list(res.get("warnings", []))
    invalid = [r for r in res.get("runs", []) if r.get("limited_by") == "invalid"]
    if invalid:
        notes.append(f"{len(invalid)} runs rejected as invalid by the simulator")
    return not invalid and "error" not in res, res, notes
