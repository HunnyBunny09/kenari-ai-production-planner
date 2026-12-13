"""Look-ahead scheduler.

`simulate` plays the coming days on our own copy of the factory (same rules as the simulator) and decides, day by day,
which orders run on which station. Only the first day becomes tomorrow's plan; the rest is a forecast we use to
(1) see which orders will be late and why, (2) know when each material is needed, (3) judge overtime.

Priority rule = ATC (Apparent Tardiness Cost), a classic dispatching rule:
    priority = penalty_per_day / remaining_work_days * exp(-spare_days / (2 * average_work_days))
High penalty, little work left and little spare time -> goes first."""
import math
from collections import defaultdict

OT_MAX = 120
OT_COST = 3.0


def remaining_days(W, o):
    return sum(max(0, o["qty"] - o["done"][s]) * W.ct(o["product"], s) / W.base_cap(s) for s in o["route"])


def target_out(W, o, s, d):
    """Good units station s should deliver so later stations can still finish the order after their own scrap."""
    i = o["route"].index(s)
    y = 1.0
    for st in o["route"][i + 1:]:
        y *= 1 - W.scrap(st, o["product"], d)
    return o["qty"] if i == len(o["route"]) - 1 else math.ceil(o["qty"] / y) + 1


def priorities(W, open_orders, d):
    work = {o["id"]: max(remaining_days(W, o), 0.05) for o in open_orders}
    pbar = max(0.5, sum(work.values()) / max(1, len(work)))
    pr, slack = {}, {}
    for o in open_orders:
        p = work[o["id"]]
        sl = o["due"] - d + 1 - p              # spare days (finishing on the due day is on time)
        slack[o["id"]] = sl
        pr[o["id"]] = o["penalty"] / p * math.exp(-max(sl, 0) / (2 * pbar))
    return pr, slack


def group_by_product(cands, last_prod):
    """Keep orders of the same product together on a station to save changeovers."""
    groups = {}
    for o in cands:
        groups.setdefault(o["product"], []).append(o)
    prods = list(groups)
    if last_prod in groups and prods.index(last_prod) <= 1:   # continue what the station is already set up for
        prods.remove(last_prod)
        prods.insert(0, last_prod)
    return [o for p in prods for o in groups[p]]


def simulate(W, *, constrained, supply=None, ot_today=None, rule_ot=True, end=None, with_forecast=False):
    """Play days W.day..end. constrained=False ignores materials (to measure material demand).
    ot_today: explicit overtime for the first day {station: minutes} (all orders may use it);
    otherwise overtime is added by rule, only for urgent orders. Returns runs for day 1 plus the forecast."""
    d0, end = W.day, end or W.last_day
    src = W.orders + (W.forecast_orders() if with_forecast else [])
    orders = [dict(o, done=dict(o["done"])) for o in src]
    stock = defaultdict(float, supply["stock"]) if constrained else None
    last = dict(W.b["last_product_on_station"])
    out = dict(runs=[], ot_today={}, completion={}, late_cost=0.0, ot_cost=0.0, late_days={},
               consumption=defaultdict(lambda: defaultdict(float)),
               cons_by_order=defaultdict(lambda: defaultdict(lambda: defaultdict(float))),
               load=defaultdict(float), cap=defaultdict(float), ot=defaultdict(float),
               blockers=defaultdict(lambda: defaultdict(int)), first_use=defaultdict(dict))
    for d in range(d0, end + 1):
        if constrained:
            for m, q in supply["arrivals"].get(d, {}).items():
                stock[m] += q
            for m, q in supply["holds"].get(d, {}).items():
                stock[m] = max(0.0, stock[m] - q)
        open_ = [o for o in orders if o["id"] not in out["completion"] and o.get("release", 0) <= d]
        pr, slack = priorities(W, open_, d)
        for s in W.stations:
            cands = [o for o in open_ if s in o["route"]]
            if not cands:
                continue
            cands = group_by_product(sorted(cands, key=lambda o: -pr[o["id"]]), last[s])
            base = W.cap(s, d)
            if W.is_down(s, d):
                ot_allow, ot_all = 0, False        # no overtime on a machine that is fully down
            elif d == d0 and ot_today is not None:
                ot_allow, ot_all = ot_today.get(s, 0), True
            else:
                ot_allow, ot_all = (OT_MAX if rule_ot else 0), False
            used = 0.0
            phases = [(base, None)] + ([(base + ot_allow, "ot")] if ot_allow > 0 else [])
            for cap_total, phase in phases:
                for o in cands:
                    if phase == "ot" and not ot_all and slack[o["id"]] >= 1:
                        continue                   # rule overtime only for urgent orders
                    i = o["route"].index(s)
                    avail = math.ceil(o["qty"] * 1.15) - o["done"][s] if i == 0 else o["done"][o["route"][i - 1]] - o["done"][s]
                    r = W.scrap(s, o["product"], d)
                    want = math.ceil(max(0, target_out(W, o, s, d) - o["done"][s]) / (1 - r))
                    q = min(avail, want)
                    if q <= 0:
                        continue
                    ct = W.ct(o["product"], s)
                    setup = 0 if last[s] == o["product"] else W.setup(s)
                    left = cap_total - used
                    capq = int((left - setup) // ct) if left > setup else 0
                    lines = W.bom_at(o["product"], s, d)
                    matq, short_m = 10 ** 9, None
                    if constrained:
                        for m, qq in lines:
                            mq = int(stock[m] // qq)
                            if mq < matq:
                                matq, short_m = mq, m
                    qty = min(q, capq, matq)
                    if qty < q and d < o["due"] + 30:
                        if matq < min(q, capq):
                            out["blockers"][o["id"]][f"material {short_m}"] += 1
                        elif base <= 0:
                            out["blockers"][o["id"]][f"{s} down"] += 1
                        elif phase is None and capq < q:
                            out["blockers"][o["id"]][f"capacity on {s}"] += 1
                    if qty <= 0:
                        continue
                    if setup and qty < want and qty * ct < setup and slack[o["id"]] > 3:
                        continue                   # not worth a changeover for a tiny batch (unless urgent)
                    used += setup + qty * ct
                    last[s] = o["product"]
                    for m, qq in lines:
                        if constrained:
                            stock[m] -= qq * qty
                        out["consumption"][m][d] += qq * qty
                        out["cons_by_order"][m][d][o["id"]] += qq * qty
                        out["first_use"][m].setdefault(o["id"], d)
                    good = int(round(qty * (1 - r)))
                    o["done"][s] += good
                    if d == d0:
                        prev = next((x for x in out["runs"] if x["order"] == o["id"] and x["station"] == s), None)
                        if prev:
                            prev["qty"] += qty
                        else:
                            out["runs"].append(dict(order=o["id"], station=s, qty=qty))
            ot_used = max(0.0, used - base)
            ot_used = min(ot_allow, math.ceil(ot_used / 10) * 10) if ot_used > 0 else 0
            out["load"][(s, d)] = used
            out["cap"][(s, d)] = base
            out["ot"][(s, d)] = ot_used
            out["ot_cost"] += ot_used * OT_COST
            if d == d0 and ot_used:
                out["ot_today"][s] = ot_used
        for o in open_:
            if o["done"][o["route"][-1]] >= o["qty"]:
                out["completion"][o["id"]] = d
            elif d >= o["due"]:
                out["late_cost"] += o["penalty"]
                out["late_days"][o["id"]] = out["late_days"].get(o["id"], 0) + 1
    out["final_done"] = {o["id"]: dict(o["done"]) for o in orders}
    return out


def choose_overtime(W, supply):
    """Start from rule-based overtime, then test each station: keep overtime only where the late penalties it
    avoids are bigger than what it costs (coordinate search over 0/60/120/rule minutes)."""
    rule = simulate(W, constrained=True, supply=supply)
    best_ot = dict(rule["ot_today"])
    best = simulate(W, constrained=True, supply=supply, ot_today=best_ot)
    best_total = best["late_cost"] + best["ot_cost"]
    tried = 1
    for s in W.stations:
        if W.is_down(s, W.day):
            continue
        for v in sorted({0, 60, 120} - {best_ot.get(s, 0)}):
            trial = dict(best_ot)
            if v:
                trial[s] = v
            else:
                trial.pop(s, None)
            r = simulate(W, constrained=True, supply=supply, ot_today=trial)
            tried += 1
            total = r["late_cost"] + r["ot_cost"]
            if total < best_total - 1e-6:
                best_ot, best, best_total = trial, r, total
    best["ot_trials"] = tried
    best["ot_today"] = {s: v for s, v in best["ot_today"].items() if v}
    return best
