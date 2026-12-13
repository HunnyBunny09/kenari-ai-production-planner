"""What the 60 days of history tell us.

- Demand forecast: average units ordered per product per day -> expected material use from orders not yet received.
- Supplier reliability: how many days late each supplier really is vs promised (mean and 80th percentile).
- Maintenance: expected minutes lost per station per day -> small capacity haircut on future days."""
import csv
import math
from collections import defaultdict
from pathlib import Path

HIST_DIR = Path(__file__).resolve().parents[2] / "history"


def _pct(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, int(p * len(v)))] if v else 0


class History:
    def __init__(self, folder=HIST_DIR):
        folder = Path(folder)
        orders = list(csv.DictReader(open(folder / "orders_history.csv", encoding="utf-8")))
        days = max(1, max(int(r["order_day"]) for r in orders) - min(int(r["order_day"]) for r in orders) + 1)
        self.days = days
        qty = defaultdict(float)
        for r in orders:
            qty[r["product"]] += int(r["qty"])
        self.product_rate = {p: q / days for p, q in qty.items()}          # units per day
        self.orders_per_day = len(orders) / days
        self.avg_requested_lead = sum(int(r["requested_lead_days"]) for r in orders) / len(orders)

        late = defaultdict(list)
        for r in csv.DictReader(open(folder / "supplier_history.csv", encoding="utf-8")):
            late[r["supplier"]].append(int(r["actual_lead_days"]) - int(r["promised_lead_days"]))
        self.supplier_stats = {s: dict(n=len(v), mean_late=round(sum(v) / len(v), 2), p80_late=_pct(v, 0.8), max_late=max(v),
                                       on_time_pct=round(100 * sum(1 for x in v if x <= 0) / len(v), 1)) for s, v in late.items()}

        down = defaultdict(float)
        for r in csv.DictReader(open(folder / "maintenance_history.csv", encoding="utf-8")):
            down[r["station"]] += float(r["downtime_hours"]) * 60
        self.expected_loss = {s: m / days for s, m in down.items()}          # minutes per day

    def buffer_days(self, supplier):
        """Safety margin on a supplier's promised lead time (80th percentile of past lateness)."""
        return self.supplier_stats.get(supplier, {}).get("p80_late", 0)

    def expected_loss_min(self, station):
        return self.expected_loss.get(station, 0.0)

    def material_rate(self, material, bom_fn, day):
        """Expected use per day of a material by orders that have not arrived yet (BOM as of `day`, so ECNs count)."""
        total = 0.0
        for p, rate in self.product_rate.items():
            for m, q, _ in bom_fn(p, day):
                if m == material:
                    total += rate * q
        return total
