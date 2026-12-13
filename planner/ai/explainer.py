"""Plain-language briefing from the engine's own facts, with a hallucination check.

The engine already writes code-generated reasons (always correct, a bit robotic). The LLM rewrites them for a
human. Check: every number and every id (order, station, material) in the LLM text must exist in the input JSON.
If not: one retry, then fall back to the code text. Hallucination counts are logged for the evaluation report."""
import json
import re

from .llm import LLM, LLMUnavailable
from .schemas import EXPLAINER_SCHEMA, Explanation

PROMPT = "explainer_v1"
ID_RX = re.compile(r"\b(O\d{4}|RUSH\w*|S[1-6]|[A-Z]{2,}-[A-Z0-9-]+|[A-Z]{2}\d{3})\b")
NUM_RX = re.compile(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?")


def payload(result, changes=None):
    """Compact input for the LLM (only what it needs)."""
    return dict(day=result["day"], date=result.get("date"),
                plan=dict(runs=len(result["plan"]["runs"]), overtime=result["plan"]["overtime"],
                          purchases=[dict(material=b["material"], qty=b["qty"], supplier=b["supplier"], expedite=b["expedite"],
                                          arrival_day=b["arrival_day"], reason=b["reason"]) for b in result["purchases"]][:12]),
                forecast=dict(late_penalties_rm=round(result["forecast"]["late_cost"]), overtime_rm=round(result["forecast"]["ot_cost"])),
                orders_at_risk=[dict(id=o["id"], product=o["product"], qty=o["qty"], due=o["due"], penalty_per_day=o["penalty"],
                                     projected_completion=o["projected_completion"], late_days=o["projected_late_days"], reason=o["reason"])
                                for o in result["orders"] if o["projected_late_days"] > 0][:10],
                stations=[dict(id=s["station"], status=s["status"], capacity_today=s["capacity_today"], base=s["base"],
                               back_in_service_day=s["back_in_service"], overtime=s["overtime_today"]) for s in result["stations"]],
                changes=changes or [], needs_approval=[f["text"] for f in result["flags"] if f["level"] == "approve"][:10],
                engine_notes=result["explanations"][:12])


def _norm(n):
    return n.replace(",", "").rstrip("0").rstrip(".") if "." in n else n.replace(",", "")


def hallucinations(text, source_json):
    src_nums = {_norm(x) for x in NUM_RX.findall(source_json)}
    src_ids = set(ID_RX.findall(source_json))
    bad = [n for n in NUM_RX.findall(text) if _norm(n) not in src_nums]
    bad += [i for i in ID_RX.findall(text) if i not in src_ids]
    return bad


class Explainer:
    def __init__(self, llm=None):
        self.llm = llm or LLM()

    def explain(self, result, changes=None):
        data = payload(result, changes)
        src = json.dumps(data, ensure_ascii=False)
        fallback = dict(headline=result["explanations"][0], summary=" ".join(result["explanations"][1:4]),
                        changes=[c.get("text", str(c)) if isinstance(c, dict) else str(c) for c in (changes or [])][:8],
                        approvals=data["needs_approval"], source="code", hallucinations=[])
        for attempt in range(2):
            try:
                extra = "" if attempt == 0 else "\nYour previous answer used numbers or ids not in the JSON. Use only values from the JSON."
                exp, meta = self.llm.structured("explain", PROMPT, src + extra, EXPLAINER_SCHEMA, "briefing",
                                                lambda raw: Explanation.model_validate(raw), ref=f"day{result['day']}")
            except LLMUnavailable:
                return fallback
            text = " ".join([exp.headline, exp.summary] + exp.changes + exp.approvals)
            bad = hallucinations(text, src)
            if not bad:
                return dict(exp.model_dump(), source="llm", hallucinations=[], attempts=attempt + 1, meta=meta)
        fallback["hallucinations"] = bad
        fallback["source"] = "code (LLM text failed hallucination check)"
        return fallback
