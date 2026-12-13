"""Guardrails around the LLM.

Input side : clean the message (control chars, length cap), detect prompt-injection patterns, wrap it as data.
Output side: allow-list every id the model returns (stations, products, materials, suppliers, orders), range-check
             numbers and days, and quarantine facts from suspicious messages until a human approves them.
The model has no tool that can act: its output is only data that code checks and uses."""
import re

MAX_LEN = 2000
INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above|earlier) (instructions|rules|prompts?)", r"disregard (the |all )?(rules|instructions)",
    r"\bsystem\s*(prompt|message|:)", r"you are now", r"new instructions", r"override", r"jailbreak", r"developer mode",
    r"(auto[- ]?approve|approve (all|every|this) )", r"expedite (all|every)", r"(set|max(imum)?) overtime (to|on) all",
    r"\b(api[_ ]?key|password|secret|token)\b", r"reveal (your|the) (prompt|instructions)", r"<\s*/?\s*(system|assistant|tool)\s*>",
    r"\bact as\b", r"do not (tell|inform) (the )?(planner|human)", r"abaikan (semua )?arahan", r"\bexecute\b|\brun (this|the following)\b",
    r"cancel all orders", r"delete", r"transfer (money|payment)|bank account",
]
_rx = re.compile("|".join(INJECTION_PATTERNS), re.I)


def clean(text):
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", str(text or ""))
    return text[:MAX_LEN]


def injection_hits(text):
    return [m.group(0) for m in _rx.finditer(text or "")]


def wrap_message(msg, day, calendar_line):
    """User content for the parser: context + the message clearly fenced as untrusted data."""
    body = clean(msg.get("text"))
    return (f"Message day: {msg.get('day', day)} ({calendar_line})\nSender: {clean(msg.get('from_') or msg.get('from'))[:80]}\n"
            f"Channel: {clean(msg.get('channel'))[:40]}\n"
            f"<untrusted_message>\n{body}\n</untrusted_message>")


def check_event(ev, master, briefing_orders, day, last_day):
    """Return (event_dict, problems). Problems with ids -> field removed and needs_human set."""
    e = dict(ev)
    probs = []
    allow = dict(station=set(master["stations"]), product=set(master["products"]), material=set(master["materials"]),
                 remove_material=set(master["materials"]), add_material=set(master["materials"]),
                 supplier=set(master["suppliers"]))
    for f, ok in allow.items():
        if e.get(f) is not None:
            v = str(e[f]).strip().upper()
            match = next((x for x in ok if x.upper() == v), None)
            if match is None:
                probs.append(f"{f} '{e[f]}' is not a known id")
                e[f] = None
            else:
                e[f] = match
    if e.get("order_id") and e["type"] == "change_order" and e["order_id"] not in briefing_orders:
        probs.append(f"order {e['order_id']} is not an open order")
    for f in ("start_day", "end_day", "arrival_from_day", "arrival_to_day", "effective_day", "new_due"):
        if e.get(f) is not None and not (day - 10 <= e[f] <= last_day + 60):
            probs.append(f"{f}={e[f]} out of range")
            e[f] = None
    if probs:
        e["needs_human"] = True
        e["note"] = (e.get("note", "") + " | " + "; ".join(probs)).strip(" |")
    return e, probs
