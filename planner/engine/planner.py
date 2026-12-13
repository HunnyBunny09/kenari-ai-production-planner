"""One planning cycle: briefing + facts -> validated plan + everything a planner needs to understand it.

  1. World view (briefing corrected by message facts)
  2. Demand pass: look-ahead ignoring materials -> when each material is needed
  3. Material plan: what to buy now
  4. Production pass: look-ahead with materials (incl. today's buys), overtime chosen by cost
  5. Validate (+ simulator dry run) -> fall back to the safe baseline rule if anything is wrong
  6. Projections, risks, reasons and approval flags for the screens and the explainer"""
import time

from . import materials, scheduler
from .validator import dry_run_check, validate
from .world import World

LATE_FLAG_PENALTY = 1000     # projected late orders with at least this daily penalty need a human look
OT_FLAG_MIN = 240           # total overtime minutes per day that need approval


def plan_day(master, briefing, facts, history, client=None, fallback=None):
    t0 = time.perf_counter()
    W = World(master, briefing, facts, history)
    demand = scheduler.simulate(W, constrained=False)
    supply = W.supply()
    buys, mat_table = materials.plan_purchases(W, demand, supply)
    buys, exp_log = _confirm_expedites(W, buys)
    supply2 = W.supply(extra_buys=buys)
    prod = scheduler.choose_overtime(W, supply2)
    raw = dict(day=W.day, runs=prod["runs"], overtime=prod["ot_today"],
               purchases=[dict(material=b["material"], supplier=b["supplier"], qty=b["qty"], expedite=b["expedite"]) for b in buys])
    plan, issues = validate(raw, master, briefing)
    used_fallback, dry = False, None
    if client is not None:
        ok, dry, notes = dry_run_check(client, plan)
        issues += notes
        if not ok and fallback is not None:
            plan, more = validate(fallback.plan(briefing), master, briefing)
            issues += ["engine plan failed the dry run - using the baseline rule"] + more
            used_fallback = True
    out = dict(day=W.day, date=master.get("calendar", {}).get(str(W.day)), plan=plan, issues=issues, used_fallback=used_fallback,
               orders=_order_view(W, prod), stations=_station_view(W, prod), materials=_material_view(W, mat_table),
               purchases=buys, expedite_tests=exp_log, facts=facts,
               forecast=dict(late_cost=prod["late_cost"], ot_cost=prod["ot_cost"],
                             expedite_cost=round(sum(b["premium"] for b in buys), 2), ot_trials=prod["ot_trials"]),
               dry_run=dry)
    out["flags"] = _flags(out)
    out["explanations"] = _explain(out)
    out["plan_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return out


EXP_MARGIN = 1.2   # keep an expedite only if the what-if shows penalties avoided > 1.2 x premium


def _confirm_expedites(W, buys):
    """What-if test of expedite candidates by backward elimination, on a look-ahead that includes EXPECTED orders
    (history rate, penalty weighted down). Start with all candidates (parts only useful together, e.g. IC-WIFI +
    DISPLAY for SM900, are judged together); for each, try the smaller 'known orders only' size, then dropping it.
    Keep the cheapest version whose avoided penalties exceed EXP_MARGIN x premium."""
    normal = [b for b in buys if not b["expedite"]]
    kept = sorted([b for b in buys if b["expedite"]], key=lambda b: -b["premium"])
    log = []
    if not kept:
        return normal, log

    def cost(exp):
        r = scheduler.simulate(W, constrained=True, supply=W.supply(extra_buys=normal + exp), with_forecast=True)
        return r["late_cost"] + r["ot_cost"]

    cur = cost(kept)
    for b in list(kept):
        rest = [x for x in kept if x is not b]
        c_none = cost(rest)
        options = [(c_none, None)]
        if b.get("alt"):
            options.append((cost(rest + [b["alt"]]), b["alt"]))
        # net cost of each choice = forecast penalties + premium (with margin on premium)
        best_c, best_b = cur + EXP_MARGIN * b["premium"], b
        for c, alt in options:
            total = c + (EXP_MARGIN * alt["premium"] if alt else 0)
            if total < best_c:
                best_c, best_b = total, alt
        saved = c_none - (cur if best_b is b else (best_c - EXP_MARGIN * best_b["premium"] if best_b else c_none))
        log.append(dict(material=b["material"], qty=b["qty"], premium=b["premium"], saved_if_kept=round(c_none - cur, 2),
                        decision="keep" if best_b is b else ("smaller" if best_b else "drop")))
        if best_b is b:
            b["reason"] += f" | what-if: avoids ~RM {c_none - cur:,.0f} penalties vs RM {b['premium']:,.0f} premium"
            continue
        kept = rest + ([best_b] if best_b else [])
        if best_b:
            best_b["reason"] += f" | what-if: avoids ~RM {saved:,.0f} penalties vs RM {best_b['premium']:,.0f} premium"
        cur = cost(kept)
    for b in kept:
        b.pop("alt", None)
    return normal + kept, log


def _order_view(W, prod):
    rows = []
    for o in sorted(W.orders, key=lambda o: (o["due"], -o["penalty"])):
        comp = prod["completion"].get(o["id"])
        late = (comp - o["due"]) if comp else (W.last_day - o["due"] + 1)
        late = max(0, late)
        blk = prod["blockers"].get(o["id"], {})
        reason = max(blk, key=blk.get) if blk else ""
        today = {r["station"]: r["qty"] for r in prod["runs"] if r["order"] == o["id"]}
        risk = "LATE" if W.day > o["due"] else ("AT RISK" if late > 0 else ("TIGHT" if comp and comp >= o["due"] - 1 else "OK"))
        rows.append(dict(id=o["id"], product=o["product"], qty=o["qty"], due=o["due"], penalty=o["penalty"], rush=o["rush"],
                         route=o["route"], done=o["done"], progress={s: round(min(1, o["done"][s] / max(1, o["qty"])), 3) for s in o["route"]},
                         planned_today=today, projected_completion=comp, projected_late_days=late,
                         projected_late_cost=late * o["penalty"], risk=risk, reason=reason))
    return rows


def _station_view(W, prod):
    rows = []
    for s in W.stations:
        nxt = [dict(day=d, capacity=round(W.cap(s, d)), status=W.status(s, d), planned=round(prod["load"].get((s, d), 0)),
                    overtime=prod["ot"].get((s, d), 0)) for d in range(W.day, min(W.last_day, W.day + 9) + 1)]
        known = sorted(d for (st, d), l in W.loss.items() if st == s and d >= W.day and l > 0)
        rows.append(dict(station=s, name=W.ST[s]["name"], status=W.status(s, W.day), base=W.base_cap(s),
                         capacity_today=round(W.cap(s, W.day)), overtime_today=prod["ot_today"].get(s, 0),
                         planned_today=round(prod["load"].get((s, W.day), 0)),
                         back_in_service=(max(known) + 1) if known else None, next_days=nxt,
                         last_product=W.b["last_product_on_station"].get(s)))
    return rows


def _material_view(W, table):
    pos = W.open_pos()
    for r in table:
        r["on_order"] = [dict(po=p["id"], supplier=p["supplier"], qty=p["qty"], promised=p["promised_arrival"],
                              expected=p["expected_arrival"], delay_days=p["delay_days"]) for p in pos if p["material"] == r["material"]]
        r["obsolete_after"] = next((f["effective_day"] for f in W.ecns if f["remove_material"] == r["material"]
                                    and not any(m == r["material"] for p in W.PR for m, _, _ in W.bom(p, W.last_day))), None)
    return table


def _flags(out):
    flags = []
    for b in out["purchases"]:
        if b["expedite"]:
            flags.append(dict(level="approve", kind="expedite", text=f"Expedite {b['qty']} {b['material']} from {b['supplier']} "
                                                                     f"(premium RM {b['premium']:,.0f}): {b['reason']}"))
        elif b["needs_approval"]:
            flags.append(dict(level="approve", kind="big_purchase", text=f"Large purchase: {b['qty']} {b['material']} "
                                                                         f"(RM {b['value']:,.0f})"))
    ot = sum(out["plan"]["overtime"].values())
    if ot >= OT_FLAG_MIN:
        flags.append(dict(level="approve", kind="overtime", text=f"{ot} min overtime today (RM {ot * 3:,.0f}): "
                                                                 + ", ".join(f"{s} {v}" for s, v in out["plan"]["overtime"].items())))
    for o in out["orders"]:
        if o["projected_late_days"] > 0 and (o["rush"] or o["penalty"] >= LATE_FLAG_PENALTY):
            flags.append(dict(level="approve", kind="late_rush", text=f"{o['id']} ({o['product']}, RM {o['penalty']}/day) projected "
                                                                      f"{o['projected_late_days']} day(s) late - {o['reason'] or 'capacity'}. "
                                                                      f"Customer should be told or priorities changed."))
    for f in out["facts"]:
        if f.get("confidence", 1) < 0.7 or f.get("needs_human"):
            flags.append(dict(level="review", kind="uncertain_message", text=f"Unsure about message {f.get('message_id') or f.get('ref')}: "
                                                                             f"{f.get('note') or f.get('text', '')[:120]}"))
    for i in out["issues"]:
        flags.append(dict(level="info", kind="validator", text=i))
    if out["used_fallback"]:
        flags.append(dict(level="approve", kind="fallback", text="Engine plan failed validation; baseline rule used."))
    return flags


def _explain(out):
    """Plain-language reasons built by code (always available; the LLM explainer rewrites these, it does not invent)."""
    ex = []
    late = [o for o in out["orders"] if o["projected_late_days"] > 0]
    ex.append(f"Day {out['day']}: {len(out['plan']['runs'])} runs, {sum(out['plan']['overtime'].values())} min overtime, "
              f"{len(out['plan']['purchases'])} purchases. {len(late)} order(s) projected late "
              f"(RM {out['forecast']['late_cost']:,.0f} forecast penalties).")
    for o in sorted(late, key=lambda o: -o["projected_late_cost"])[:8]:
        ex.append(f"{o['id']} ({o['product']}, {o['qty']} pcs, due day {o['due']}) is projected to finish "
                  f"{'day ' + str(o['projected_completion']) if o['projected_completion'] else 'after the horizon'}, "
                  f"{o['projected_late_days']} day(s) late (~RM {o['projected_late_cost']:,}). Main cause: {o['reason'] or 'queue/capacity'}.")
    for s in out["stations"]:
        if s["status"] != "UP" or s["back_in_service"]:
            ex.append(f"{s['station']} {s['name']} is {s['status']} today ({s['capacity_today']} of {s['base']} min)"
                      + (f", expected back to full capacity on day {s['back_in_service']}." if s["back_in_service"] else "."))
        if s["overtime_today"]:
            ex.append(f"{s['station']}: {s['overtime_today']} min overtime because it reduces forecast late penalties by more than its cost.")
    for b in out["purchases"]:
        ex.append(f"Buy {b['qty']} {b['material']} from {b['supplier']}{' (EXPEDITE)' if b['expedite'] else ''}, arrives day "
                  f"{b['arrival_day']}: {b['reason']}.")
    return ex
