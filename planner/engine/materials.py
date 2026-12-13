"""Material planning: time-phased needs vs real supply -> what to buy now, from whom, expedite or not.

Per material, every day:
  known use     = from the look-ahead schedule of open orders (BOM by production day, so ECNs count)
  forecast use  = orders not received yet: history rate x BOM, starting 3 days from now (new orders need time)
  projection    = stock + deliveries at their REAL arrival day (supplier delays applied) - quality holds - use
  protect until = arrival of the fastest normal supplier + its lateness buffer (history p80) + 1 review day.
                  Anything needed before that can only be covered by buying today.
  -> buy today the deficit up to `protect until` (order-up-to policy). Later needs are bought on later days,
     when we know more (cancellations, ECNs).
  Supplier: cheapest option still arriving (with buffer) before the first shortage day, else the fastest.
  Expedite: only for KNOWN orders that would otherwise be late, and only if penalties avoided > 50% premium."""
import math

EXP_LEAD, EXP_FACTOR = 2, 1.5
EXP_SCREEN = 0.5           # rough pre-screen; the planner then tests each candidate with a what-if look-ahead
FORECAST_START = 3          # days until a newly received order starts consuming material
FORECAST_STOP = 3           # no forecast use in the last days (new orders then are due after the scenario)


def round_qty(qty, opt):
    q = max(int(math.ceil(qty)), opt["moq"])
    return int(math.ceil(q / opt["order_multiple"]) * opt["order_multiple"])


def _project(W, m, supply, cons, rate):
    d0, end = W.day, W.last_day
    pk = pf = supply["stock"].get(m, 0)
    known, fc = {}, {}
    for d in range(d0, end + 1):
        delta = supply["arrivals"].get(d, {}).get(m, 0) - supply["holds"].get(d, {}).get(m, 0) - cons.get(d, 0)
        pk += delta
        pf += delta - (rate if d0 + FORECAST_START <= d <= end - FORECAST_STOP else 0)
        known[d], fc[d] = pk, pf
    return known, fc


def plan_purchases(W, demand, supply):
    d0, end = W.day, W.last_day
    hist = W.hist
    orders = {o["id"]: o for o in W.orders}
    buys, table = [], []
    for m, info in W.MT.items():
        opts = info["supplier_options"]
        cons = demand["consumption"].get(m, {})
        rate = hist.material_rate(m, W.bom, min(end, d0 + FORECAST_START))
        known, fc = _project(W, m, supply, cons, rate)
        cands = []
        for o in opts:
            arr, refs = W.delay_for(o["supplier"], d0 + o["lead_days"])
            cands.append(dict(opt=o, arrival=arr, safe=arr + hist.buffer_days(o["supplier"]), delay_refs=refs))
        fastest = min(cands, key=lambda c: (c["safe"], c["opt"]["price_factor"]))
        protect = min(end, fastest["safe"] + 1)
        first_short = next((d for d in range(d0, end + 1) if known[d] < -1e-6), None)
        first_fc_short = next((d for d in range(d0, end + 1) if fc[d] < -1e-6), None)
        row = dict(material=m, name=info["name"], unit_cost=info["unit_cost"], stock=supply["stock"].get(m, 0),
                   need_next_5=round(sum(cons.get(d, 0) for d in range(d0, d0 + 5)), 2), need_total=round(sum(cons.values()), 2),
                   forecast_per_day=round(rate, 1), first_short_day=first_short, first_forecast_short_day=first_fc_short,
                   projection=[round(known[d], 1) for d in range(d0, end + 1)],
                   projection_with_forecast=[round(fc[d], 1) for d in range(d0, end + 1)],
                   protect_until=protect, buys=[], decision="ok", reason="")
        table.append(row)
        deficit = max([0.0] + [-fc[d] for d in range(d0, protect + 1)])
        if deficit <= 0:
            if first_fc_short is not None:
                row.update(decision="wait", reason=f"projected short from day {first_fc_short}; still time to order later")
            continue
        need_day = first_fc_short
        in_time = [c for c in cands if c["safe"] <= need_day]
        best = min(in_time, key=lambda c: (c["opt"]["price_factor"], c["arrival"])) if in_time else fastest
        exp_qty = 0
        # ---- expedite candidate: something (known or expected orders) runs short before the normal delivery.
        # The planner decides by what-if simulation; here we only size it: full = cover until normal delivery
        # (incl. expected orders, max 10 days), alt = known orders only.
        exp_arr = d0 + EXP_LEAD
        short_any = next((d for d in range(d0, end + 1) if fc[d] < -1e-6 or known[d] < -1e-6), None)
        if short_any is not None and short_any < best["arrival"] and exp_arr < best["arrival"] and exp_arr <= end:
            last = min(best["arrival"], d0 + EXP_LEAD + 10, end + 1)
            gap_known = max([0.0] + [-known[d] for d in range(d0, last)])
            gap_full = max([gap_known] + [-fc[d] for d in range(d0, last)])
            hit = sorted({oid for d in range(short_any, last) for oid in demand["cons_by_order"].get(m, {}).get(d, {})})

            def mk(q):
                eopt = min(opts, key=lambda o: round_qty(q, o) * info["unit_cost"] * o["price_factor"])
                eq = round_qty(q, eopt)
                prem = eq * info["unit_cost"] * eopt["price_factor"] * (EXP_FACTOR - 1)
                return dict(material=m, supplier=eopt["supplier"], qty=eq, expedite=True, arrival_day=exp_arr,
                            premium=round(prem, 2), value=round(eq * info["unit_cost"] * eopt["price_factor"] * EXP_FACTOR, 2),
                            needs_approval=True, orders_helped=hit,
                            reason=f"short from day {short_any} (open{' + expected' if gap_full > gap_known else ''} orders); "
                                   f"normal delivery only day {best['arrival']}")
            if gap_full > 0:
                cand = mk(gap_full)
                if 0 < gap_known and round_qty(gap_known, cand and opts[0]) < cand["qty"]:
                    cand["alt"] = mk(gap_known)
                buys.append(cand)
                row["buys"].append(cand)
        rest = deficit                      # normal order always covers the full need (expedite may be rejected)
        if rest > 0 and best["arrival"] <= end:
            o = best["opt"]
            q = round_qty(rest, o)
            buf = hist.buffer_days(o["supplier"])
            why = (f"covers projected need (open + expected orders) up to day {protect}; first gap day {need_day}; "
                   f"{o['supplier']} arrives day {best['arrival']}" + (f" (+{buf}d reliability buffer)" if buf else "")
                   + (f", includes announced supplier delay" if best["delay_refs"] else "")
                   + ("" if best["safe"] <= need_day else "; arrives after the gap starts"))
            b = dict(material=m, supplier=o["supplier"], qty=q, expedite=False, arrival_day=best["arrival"], premium=0.0,
                     value=round(q * info["unit_cost"] * o["price_factor"], 2),
                     needs_approval=q * info["unit_cost"] * o["price_factor"] > 50000, reason=why)
            buys.append(b)
            row["buys"].append(b)
        row["decision"] = "buy" if row["buys"] else ("short" if first_short is not None else "ok")
        row["reason"] = row["reason"] or "; ".join(b["reason"] for b in row["buys"])
    return buys, table
