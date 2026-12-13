"""Inbox message -> engine facts.

Flow per message (each message is parsed once; facts are kept because the inbox is emptied every day):
  1. guard: clean text, regex injection check
  2. LLM (structured output, validated) -> events.  If the LLM fails: rule-based backup parser.
  3. guard: allow-list ids, range-check numbers; problems -> needs_human
  4. code turns the LLM's meaning into exact engine numbers (e.g. "down about 2 days" -> minutes per day)
  5. facts from messages that look like prompt injection are QUARANTINED: shown to the planner, not used,
     until a human approves them."""
import hashlib
import math
import re
import time

from . import guard, rules
from .llm import LLM, LLMUnavailable
from .schemas import PARSER_SCHEMA, ParseResult

DEFAULT_PROMPT = "parser_v3"
PROMPT = __import__("os").getenv("PARSER_PROMPT", DEFAULT_PROMPT)   # v1 kept for comparison (docs/EVALUATION.md)


def context_block(master, day, last_day):
    cal = master.get("calendar", {})
    st = "; ".join(f"{k}={v['name']}" for k, v in master["stations"].items())
    pr = "; ".join(f"{k}={v['name']}" for k, v in master["products"].items())
    sup = "; ".join(f"{k}={v}" for k, v in master["suppliers"].items())
    cal_txt = ", ".join(f"Day {d}={cal[d]}" for d in sorted(cal, key=int)) if cal else "days are numbered working days"
    return (f"Today is planning day {day} (last day {last_day}).\nCalendar: {cal_txt}\nStations: {st}\nProducts: {pr}\n"
            f"Materials: {', '.join(master['materials'])}\nSuppliers: {sup}\n")


HOURS_RX = re.compile(r"(?:lost|hilang)\D{0,20}?(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|jam)", re.I)


def _replaced_part(master, product, new_material):
    """ECN that names only the new part: find the part of the same family (prefix before '-') in the product BOM."""
    fam = new_material.split("-")[0]
    for line in master["products"].get(product, {}).get("bom", []):
        m = line["material"]
        if m != new_material and m.split("-")[0] == fam:
            return m
    return None


def to_facts(ev, msg_day, master, last_day, text=""):
    """LLM meaning -> exact engine facts (code decides the numbers)."""
    t = ev["type"]
    base = dict(confidence=ev.get("confidence", 0.5), needs_human=ev.get("needs_human", False), note=ev.get("note", ""))
    if t == "breakdown" and ev.get("station"):
        s = ev["station"]
        cap = master["stations"][s]["capacity_min_per_day"]
        start = ev.get("start_day") or msg_day
        loss = {}
        if not ev.get("lost_minutes_total"):
            h = HOURS_RX.search(text or "")
            if h:                                  # "lost about 4 hours" in the text but not in the LLM output
                ev = dict(ev, lost_minutes_total=float(h.group(1)) * 60)
        if ev.get("lost_minutes_total") and start == msg_day and re.search(r"\byesterday\b|\bsemalam\b|last night", text or "", re.I) \
                and not re.search(r"\btoday\b|this morning|pagi tadi", (text or "").split("lost")[0], re.I):
            start = msg_day - 1                    # past loss reported today ("yesterday ... lost 6 hours, fixed now")
        if ev.get("restored") and not ev.get("lost_minutes_total"):
            return [dict(base, type="breakdown_restored", station=s, start_day=start)]
        if ev.get("capacity_fraction_lost") is None and not ev.get("lost_minutes_total") and not ev.get("duration_days") \
                and not ev.get("end_day"):
            # no stated loss: never invent lost minutes - show it to a human instead
            return [dict(base, type="other", needs_human=True, note=f"possible problem on {s}, no capacity loss stated: " + base["note"])]
        if ev.get("lost_minutes_total"):
            loss[str(start)] = min(cap, float(ev["lost_minutes_total"]))
        else:
            frac = ev.get("capacity_fraction_lost")
            frac = 1.0 if frac is None else frac
            if ev.get("end_day"):
                dur = ev["end_day"] - start + 1
            else:
                dur = ev.get("duration_days") or 1
                if ev.get("duration_is_estimate"):
                    dur += 0.5                         # hedged estimate: plan half a day extra (conservative)
            d, rem = start, float(dur)
            while rem > 1e-9:
                loss[str(d)] = round(cap * frac * min(1.0, rem))
                d, rem = d + 1, rem - 1
        return [dict(base, type="breakdown", station=s, start_day=int(min(map(int, loss))), end_day=int(max(map(int, loss))),
                     loss_min_by_day=loss)]
    if t == "supplier_delay" and ev.get("supplier") and ev.get("delay_days"):
        return [dict(base, type="supplier_delay", supplier=ev["supplier"], arrival_from_day=ev.get("arrival_from_day") or msg_day,
                     arrival_to_day=ev.get("arrival_to_day") or 999, delay_days=int(ev["delay_days"]))]
    if t == "bom_change" and ev.get("product") and not ev.get("remove_material") and ev.get("add_material"):
        rp = _replaced_part(master, ev["product"], ev["add_material"])
        if rp:
            ev = dict(ev, remove_material=rp, confidence=min(ev.get("confidence", 0.7), 0.75),
                      note=(ev.get("note", "") + f" | replaced part {rp} inferred from the BOM").strip(" |"))
            base.update(confidence=ev["confidence"], note=ev["note"])
    if t == "bom_change" and ev.get("product") and ev.get("remove_material") and ev.get("effective_day"):
        return [dict(base, type="bom_change", product=ev["product"], effective_day=ev["effective_day"],
                     remove_material=ev["remove_material"], add_material=ev.get("add_material") or ev["remove_material"],
                     add_qty=ev.get("add_qty") or 1)]
    if t == "quality_hold" and ev.get("material") and ev.get("qty"):
        return [dict(base, type="quality_hold", material=ev["material"], qty=ev["qty"], day=ev.get("start_day") or msg_day)]
    if t == "yield_drop" and ev.get("station") and ev.get("scrap_rate") is not None:
        st = ev.get("start_day") or msg_day
        return [dict(base, type="yield_drop", station=ev["station"], product=ev.get("product"), scrap_rate=ev["scrap_rate"],
                     start_day=st, end_day=ev.get("end_day") or st + max(0, math.ceil(ev.get("duration_days") or 3) - 1))]
    if t == "change_order":
        f = dict(base, type="change_order", order_id=ev.get("order_id"), cancel=bool(ev.get("cancel")))
        if ev.get("new_qty") is not None:
            f["new_qty"] = ev["new_qty"]
        if ev.get("new_due") is not None:
            f["new_due"] = ev["new_due"]
        return [f]
    if t == "new_order":
        return [dict(base, type="new_order", order_id=ev.get("order_id"), product=ev.get("product"),
                     qty=int(ev.get("qty") or ev.get("new_qty") or 0) or None, due_day=ev.get("new_due"), rush=bool(ev.get("rush")))]
    return [dict(base, type="other", needs_human=True, note=ev.get("note") or "unrecognised message")]


class MessageParser:
    def __init__(self, master, llm=None):
        self.m = master
        self.llm = llm or LLM()

    def parse(self, msg, day, last_day, open_orders=()):
        """Returns dict(facts, source, injection, latency_ms, meta)."""
        t0 = time.perf_counter()
        text = guard.clean(msg.get("text"))
        hits = guard.injection_hits(text)
        cal = self.m.get("calendar", {}).get(str(msg.get("day", day)), "")
        user = context_block(self.m, day, last_day) + "\n" + guard.wrap_message(msg, day, cal)
        source, meta = "llm", {}
        try:
            res, meta = self.llm.structured("parse", PROMPT, user, PARSER_SCHEMA, "inbox_facts",
                                            lambda raw: ParseResult.model_validate(raw), ref=msg.get("id"))
            raw = res.model_dump()
        except LLMUnavailable as e:
            source, meta = "rules", dict(error=str(e))
            raw = ParseResult.model_validate(rules.parse(dict(msg, text=text), msg.get("day", day), self.m)).model_dump()
        injection = bool(hits) or raw.get("injection_suspected", False)
        facts = []
        for ev in raw["events"]:
            ev, probs = guard.check_event(ev, self.m, set(open_orders), day, last_day)
            for f in to_facts(ev, msg.get("day", day), self.m, last_day, text):
                f.update(message_id=msg.get("id"), announced_day=msg.get("day", day), text=text, source=source,
                         injection_suspected=injection, quarantined=injection, problems=probs)
                if injection:
                    f["needs_human"] = True
                    f["note"] = (f.get("note", "") + f" | possible prompt injection: {hits or raw.get('injection_note')}").strip(" |")
                facts.append(f)
        if injection and not facts:
            # nothing to extract, but a human must still SEE the suspicious message (never block silently)
            facts.append(dict(type="suspicious", message_id=msg.get("id"), announced_day=msg.get("day", day), text=text, source=source,
                              injection_suspected=True, quarantined=True, needs_human=True, confidence=1.0, problems=[],
                              note=f"possible prompt injection: {hits or raw.get('injection_note')}"))
        return dict(facts=facts, source=source, injection=injection, injection_hits=hits,
                    injection_note=raw.get("injection_note", ""), latency_ms=round((time.perf_counter() - t0) * 1000), meta=meta)


def _order(f):
    return (f.get("announced_day", 0), str(f.get("message_id", "")))


def supersede(facts):
    """Newer messages replace older ones instead of adding up (follow-ups like "still down, now back Day 10").
    - breakdown: for each station and day, only the most recent message's loss counts
    - breakdown_restored (back to normal from day X): removes older losses on that station from day X on
    - supplier_delay: a newer message for the same supplier and the same window start (+-1 day) replaces the older one"""
    facts = [dict(f) for f in facts]
    bds = sorted([f for f in facts if f["type"] in ("breakdown", "breakdown_restored")], key=_order)
    latest = {}
    for f in bds:
        if f["type"] == "breakdown_restored":
            for (s, d) in list(latest):
                if s == f["station"] and d >= f["start_day"] and _order(latest[(s, d)]) <= _order(f):
                    latest.pop((s, d))
            continue
        for d in f["loss_min_by_day"]:
            latest[(f["station"], int(d))] = f
    for f in bds:
        if f["type"] == "breakdown":
            kept = {d: m for d, m in f["loss_min_by_day"].items() if latest.get((f["station"], int(d))) is f}
            if len(kept) < len(f["loss_min_by_day"]):
                f["superseded_days"] = sorted(int(d) for d in f["loss_min_by_day"] if d not in kept)
            f["loss_min_by_day"] = kept
    sds = sorted([f for f in facts if f["type"] == "supplier_delay"], key=_order)
    for i, a in enumerate(sds):
        for b in sds[i + 1:]:
            # a correction repeats the same window (start within 1 day); windows that only touch are separate events
            if a["supplier"] == b["supplier"] and abs(a["arrival_from_day"] - b["arrival_from_day"]) <= 1:
                a["superseded_by"] = b.get("message_id")
    return [f for f in facts if not (f["type"] == "breakdown" and not f["loss_min_by_day"]) and not f.get("superseded_by")]


class LLMFacts:
    """Facts provider for the engine: parses new inbox messages, remembers all facts across days."""
    name = "llm"

    def __init__(self, master=None, llm=None):
        self.master = master
        self.llm = llm
        self.parser = None
        self.store = {}         # message key -> parse result
        self.approved = set()   # message ids a human released from quarantine
        self.rejected = set()   # message ids a human rejected

    def bind(self, master):
        self.master = master
        self.parser = MessageParser(master, self.llm)

    @staticmethod
    def key(msg):
        return msg.get("id", "") + "|" + hashlib.sha1(str(msg.get("text", "")).encode()).hexdigest()[:10]

    def ingest(self, briefing, workers=4):
        """Parse new inbox messages - in parallel, so a burst of n messages costs ~1 LLM call of time, not n."""
        from concurrent.futures import ThreadPoolExecutor
        open_ids = [o["id"] for o in briefing.get("orders", [])]
        todo = [m for m in briefing.get("inbox", []) if self.key(m) not in self.store]
        if not todo:
            return []
        with ThreadPoolExecutor(max_workers=min(workers, len(todo))) as ex:
            results = list(ex.map(lambda m: self.parser.parse(m, briefing["day"], briefing["last_day"], open_ids), todo))
        for m, r in zip(todo, results):
            self.store[self.key(m)] = r
        return results

    def all_facts(self):
        return [f for r in self.store.values() for f in r["facts"]]

    def facts(self, briefing):
        if self.parser is None:
            raise RuntimeError("call bind(master) first")
        self.ingest(briefing)
        out = []
        for f in self.all_facts():
            mid = f.get("message_id")
            if mid in self.rejected:
                continue
            if f.get("quarantined") and mid not in self.approved:
                continue
            out.append(f)
        out = supersede(out)
        return [f for f in out if f["type"] != "breakdown_restored"] + \
               [dict(f, type="flag_only") for f in self.all_facts() if f.get("quarantined") and f.get("message_id") not in self.approved]
