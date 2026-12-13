"""The planner's picture of the coming days: the briefing corrected by the facts from the messages."""
import math
from collections import defaultdict


class World:
    def __init__(self, master, briefing, facts, history):
        self.m, self.b, self.hist = master, briefing, history
        self.day, self.last_day = briefing["day"], briefing["last_day"]
        self.ST, self.PR, self.MT = master["stations"], master["products"], master["materials"]
        self.stations = sorted(self.ST)
        self.facts = [f for f in facts if f.get("valid", True)]
        self.loss = defaultdict(float)
        for f in self._f("breakdown"):
            for d, m in f["loss_min_by_day"].items():
                self.loss[(f["station"], int(d))] += float(m)
        self.ecns = sorted(self._f("bom_change"), key=lambda f: f["effective_day"])
        self.yields = self._f("yield_drop")
        self.delays = sorted(self._f("supplier_delay"), key=lambda f: f.get("announced_day", 0))
        self._bom = {}
        self.orders = [dict(id=o["id"], product=o["product"], qty=o["qty"], due=o["due"], penalty=o["penalty_per_day"],
                            rush=o.get("rush", False), received_day=o["received_day"],
                            route=list(self.PR[o["product"]]["routing_min_per_unit"]), done=dict(o["wip"]))
                       for o in briefing["orders"]]

    def forecast_orders(self, step=3, weight=0.8):
        """Expected orders not received yet (history rate per product), for what-if tests only.
        Penalty is weighted down because these orders may never come."""
        if getattr(self, "_fc", None) is not None:
            return self._fc
        pens = [o["penalty"] for o in self.orders if not o["rush"]] or [250]
        pen = sum(pens) / len(pens) * weight
        lead = round(self.hist.avg_requested_lead)
        out = []
        for p, rate in self.hist.product_rate.items():
            for r in range(self.day + 1, self.last_day - 2, step):
                q = int(round(rate * step))
                if q <= 0:
                    continue
                out.append(dict(id=f"FC-{p}-{r}", product=p, qty=q, due=r + lead, penalty=pen, rush=False, received_day=r,
                                release=r, forecast=True, route=list(self.PR[p]["routing_min_per_unit"]),
                                done={s: 0 for s in self.PR[p]["routing_min_per_unit"]}))
        self._fc = out
        return out

    def _f(self, t):
        return [f for f in self.facts if f["type"] == t]

    # ---- stations
    def base_cap(self, s):
        return self.ST[s]["capacity_min_per_day"]

    def setup(self, s):
        return self.ST[s]["setup_min"]

    def ct(self, p, s):
        return self.PR[p]["routing_min_per_unit"][s]

    def cap(self, s, d):
        """Minutes available on station s on day d (before overtime)."""
        c = self.base_cap(s) - self.loss.get((s, d), 0)
        if d > self.day and (s, d) not in self.loss:      # unknown future breakdowns: expected loss from history
            c -= self.hist.expected_loss_min(s)
        return max(0.0, c)

    def is_down(self, s, d):
        return self.loss.get((s, d), 0) >= self.base_cap(s)

    def status(self, s, d):
        l = self.loss.get((s, d), 0)
        return "DOWN" if l >= self.base_cap(s) else ("DEGRADED" if l > 0 else "UP")

    def scrap(self, s, p, d):
        r = 0.01 if s == "S5" else 0.005
        for f in self.yields:
            if f["station"] == s and f["start_day"] <= d <= f["end_day"] and f.get("product") in (None, p):
                r = max(r, float(f["scrap_rate"]))
        return r

    # ---- materials
    def bom(self, p, d):
        """BOM of product p for production on day d, after ECNs effective by then: [(material, qty, station)]."""
        key = (p, tuple(f["effective_day"] <= d for f in self.ecns if f["product"] == p))
        if key not in self._bom:
            lines = [(l["material"], l["qty"], l["station"]) for l in self.PR[p]["bom"]]
            for f in self.ecns:
                if f["product"] == p and d >= f["effective_day"]:
                    st = next((x[2] for x in lines if x[0] == f["remove_material"]), None) or f.get("add_station") \
                        or list(self.PR[p]["routing_min_per_unit"])[0]
                    lines = [x for x in lines if x[0] != f["remove_material"]]
                    if f.get("add_material"):
                        lines.append((f["add_material"], float(f.get("add_qty", 1)), f.get("add_station") or st))
            self._bom[key] = lines
        return self._bom[key]

    def bom_at(self, p, s, d):
        return [(m, q) for m, q, st in self.bom(p, d) if st == s]

    def delay_for(self, supplier, arrival, ordered_day=None):
        """Days a delivery from `supplier` due on `arrival` is pushed back by announced delays.
        Existing POs: only delays announced after they were ordered (that is what the supplier said).
        New purchases (ordered_day=None): we assume the same disruption window applies (conservative)."""
        arr = arrival
        refs = []
        for f in self.delays:
            if f["supplier"] != supplier:
                continue
            if ordered_day is not None and ordered_day >= f.get("announced_day", 0):
                continue
            if f["arrival_from_day"] <= arr <= f["arrival_to_day"]:
                arr += int(f["delay_days"])
                refs.append(f.get("ref") or f.get("message_id"))
        return arr, refs

    def open_pos(self):
        out = []
        for p in self.b["purchase_orders"]:
            arr, refs = self.delay_for(p["supplier"], p["promised_arrival"], p["ordered_day"])
            out.append(dict(p, expected_arrival=max(arr, self.day), delay_days=arr - p["promised_arrival"], delay_refs=refs))
        return out

    def supply(self, extra_buys=()):
        """Stock today plus deliveries by their REAL expected day, minus quality holds."""
        arrivals = defaultdict(lambda: defaultdict(float))
        for p in self.open_pos():
            arrivals[p["expected_arrival"]][p["material"]] += p["qty"]
        for b in extra_buys:
            arrivals[b["arrival_day"]][b["material"]] += b["qty"]
        holds = defaultdict(lambda: defaultdict(float))
        for f in self._f("quality_hold"):
            if int(f["day"]) >= self.day:
                holds[int(f["day"])][f["material"]] += float(f["qty"])
        return dict(stock=dict(self.b["stock"]), arrivals=arrivals, holds=holds)

    def first_station(self, p):
        return list(self.PR[p]["routing_min_per_unit"])[0]
