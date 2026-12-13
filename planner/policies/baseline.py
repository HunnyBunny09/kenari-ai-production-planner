"""The course's baseline_client.py logic, wrapped as a policy so we can compare against it fairly.
Earliest-due-date scheduling, naive reorder. Ignores the inbox. Kept unchanged on purpose."""
import math


class BaselinePolicy:
    name = "baseline"

    def __init__(self, master):
        self.m = master

    def plan(self, b):
        ST, PR, MT = self.m["stations"], self.m["products"], self.m["materials"]
        cap = {s: ST[s]["capacity_min_per_day"] * {"UP": 1, "DEGRADED": 0.5, "DOWN": 0}[b["station_status"][s]] for s in ST}
        stock = dict(b["stock"])
        last = dict(b["last_product_on_station"])
        plan_done = {o["id"]: dict(o["wip"]) for o in b["orders"]}
        runs = []
        for o in sorted(b["orders"], key=lambda o: (o["due"], -o["penalty_per_day"])):
            route = list(PR[o["product"]]["routing_min_per_unit"])
            for i, s in enumerate(route):
                ct = PR[o["product"]]["routing_min_per_unit"][s]
                avail = math.ceil(o["qty"] * 1.03) - plan_done[o["id"]][s] if i == 0 else plan_done[o["id"]][route[i - 1]] - plan_done[o["id"]][s]
                setup = 0 if last[s] == o["product"] else ST[s]["setup_min"]
                capq = int((cap[s] - setup) // ct) if cap[s] > setup else 0
                lines = [l for l in PR[o["product"]]["bom"] if l["station"] == s]
                matq = min([int(stock.get(l["material"], 0) // l["qty"]) for l in lines] or [10 ** 9])
                q = min(avail, capq, matq)
                if q <= 0:
                    continue
                runs.append(dict(order=o["id"], station=s, qty=q))
                cap[s] -= setup + q * ct
                last[s] = o["product"]
                plan_done[o["id"]][s] += q
                for l in lines:
                    stock[l["material"]] -= l["qty"] * q
        need, onorder = {}, {}
        for o in b["orders"]:
            for l in PR[o["product"]]["bom"]:
                rem = o["qty"] - o["wip"][list(PR[o["product"]]["routing_min_per_unit"])[0]]
                need[l["material"]] = need.get(l["material"], 0) + max(0, rem) * l["qty"]
        for p in b["purchase_orders"]:
            onorder[p["material"]] = onorder.get(p["material"], 0) + p["qty"]
        buys = []
        for m, n in need.items():
            short = n - b["stock"].get(m, 0) - onorder.get(m, 0)
            if short > 0 and m in MT:
                opt = sorted(MT[m]["supplier_options"], key=lambda x: x["lead_days"])[0]
                buys.append(dict(material=m, supplier=opt["supplier"], qty=int(short * 1.1), expedite=False))
        return dict(day=b["day"], runs=runs, purchases=buys)
