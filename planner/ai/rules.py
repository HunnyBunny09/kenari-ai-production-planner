"""Rule-based backup parser (keywords + regular expressions). Used when the LLM is down, times out, or returns
something invalid. Lower accuracy, so every event it produces is marked needs_human and low confidence."""
import re

STATION_WORDS = [("S2", r"reflow|oven|\baoi\b"), ("S4", r"wave solder|wave"), ("S5", r"tester|\bfct\b|\bict\b|\btest\b"),
                 ("S1", r"printer|stencil|smt|pick.?and.?place|print"), ("S3", r"manual insertion|insertion"),
                 ("S6", r"final assembly|packing|pack\b")]
NUM_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "a week": 5, "week": 5, "half a day": 0.5}


def _num(s):
    s = s.lower()
    try:
        return float(s)
    except ValueError:
        return NUM_WORDS.get(s)


def _days(text):
    return [int(x) for x in re.findall(r"\bday\s*(\d{1,2})\b", text, re.I)]


def parse(msg, day, master):
    t = msg.get("text", "")
    tl = t.lower()
    ev = dict(confidence=0.4, needs_human=True, note="rule-based backup parser")
    station = next((s for s in master["stations"] if re.search(rf"\b{s}\b", t)), None) or \
        next((s for s, rx in STATION_WORDS if re.search(rx, tl)), None)
    mats = [m for m in master["materials"] if re.search(rf"\b{re.escape(m)}\b", t)]
    prods = [p for p in master["products"] if p in t]
    sup = "PACIFIC-ASIA" if re.search(r"pacific", tl) else ("KLTRADE" if re.search(r"kl ?trade", tl) else None)
    days = _days(t)
    m_days = re.search(r"(\d+(?:\.\d+)?|one|two|three|four|five|a week|week)\s*(?:working\s*)?days?", tl)
    dur = _num(m_days.group(1)) if m_days else None
    if re.search(r"\becn\b|replace .* with|now needs", tl):
        q = re.search(r"(\d+)\s*x\s*([A-Z0-9-]+)", t)
        if "replace" in tl and len(mats) >= 2:
            rm_, add = mats[0], mats[1]
            m1 = re.search(r"replace\s+([A-Z0-9-]+)\s+with\s+([A-Z0-9-]+)", t)
            if m1:
                rm_, add = m1.group(1), m1.group(2)
            ev.update(type="bom_change", product=prods[0] if prods else None, remove_material=rm_, add_material=add, add_qty=1,
                      effective_day=days[0] if days else None)
        elif q:
            ev.update(type="bom_change", product=prods[0] if prods else None, remove_material=q.group(2), add_material=q.group(2),
                      add_qty=float(q.group(1)), effective_day=days[0] if days else None)
        else:
            ev.update(type="other")
    elif sup and re.search(r"delay|slip|push|late|congestion|hold|omission", tl):
        ev.update(type="supplier_delay", supplier=sup, arrival_from_day=days[0] if days else day,
                  arrival_to_day=days[1] if len(days) > 1 else None, delay_days=int(round(dur)) if dur else 3)
    elif re.search(r"quarantin|failed inspection|qa hold|on hold", tl) and mats:
        q = re.search(r"(\d[\d,]*)\s*(pcs|units)", tl)
        ev.update(type="quality_hold", material=mats[0], qty=float(q.group(1).replace(",", "")) if q else None, start_day=day)
    elif re.search(r"yield|scrap", tl):
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", tl)
        rate = None
        if pct:
            v = float(pct.group(1)) / 100
            rate = round(1 - v, 3) if "yield" in tl and v > 0.5 else v
        ev.update(type="yield_drop", station=station, product=prods[0] if prods else None, scrap_rate=rate,
                  start_day=days[0] if days else day, end_day=days[1] if len(days) > 1 else (days[0] if days else day) + 2)
    elif station and re.search(r"down|fault|broke|offline|stopped|failed|weak|half capacity|lost|dead|not working|stuck|jam", tl):
        frac = 0.5 if re.search(r"half|weak|partial", tl) else 1.0
        hours = re.search(r"(\d+(?:\.\d+)?)\s*hours?", tl)
        start = day - 1 if "yesterday" in tl else day
        if hours and re.search(r"lost|went offline", tl):
            ev.update(type="breakdown", station=station, start_day=start, lost_minutes_total=float(hours.group(1)) * 60)
        else:
            if "tomorrow" in tl and not dur:
                dur = 1
            ev.update(type="breakdown", station=station, start_day=start, capacity_fraction_lost=frac, duration_days=dur or 1,
                      duration_is_estimate=bool(re.search(r"about|maybe|think|around|waiting", tl)))
    elif re.search(r"\b(reduce|cancel|change|increase)\b", tl) and re.search(r"\bO\d{4}\b", t):
        oid = re.search(r"\bO\d{4}\b", t).group(0)
        nums = re.findall(r"to (\d+)", tl)
        ev.update(type="change_order", order_id=oid, new_qty=int(nums[-1]) if nums else None, cancel="cancel" in tl)
    elif re.search(r"\bO\d{4}\b", t) and re.search(r"urgent|must ship|created|keyed in|priority", tl):
        q = re.search(r"(\d+)\s*(pcs|pieces)?\s*(?:[A-Z]{2}\d{3})", t)
        ev.update(type="new_order", order_id=re.search(r"\bO\d{4}\b", t).group(0), product=prods[0] if prods else None,
                  qty=float(q.group(1)) if q else None, new_due=days[0] if days else None, rush=True)
    else:
        ev.update(type="other")
    return dict(events=[ev], injection_suspected=False, injection_note="")
