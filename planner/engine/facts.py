"""Facts = structured knowledge extracted from inbox messages (by the LLM parser, or the answer key for testing).

Every fact is a dict with a `type` and fields below, plus metadata: announced_day, source, confidence, message_id.
  breakdown       station, loss_min_by_day {day: minutes}
  bom_change      product, effective_day, remove_material, add_material, add_qty, [add_station]
  supplier_delay  supplier, arrival_from_day, arrival_to_day, delay_days
  quality_hold    material, qty, day
  yield_drop      station, product|None, scrap_rate, start_day, end_day
  change_order / new_order   informational (the order book already reflects them)
  other           anything else (flagged for a human)"""
import json
from pathlib import Path

from ..truth import expected_facts

ENGINE_TYPES = {"breakdown", "bom_change", "supplier_delay", "quality_hold", "yield_drop"}
SCEN_DIR = Path(__file__).resolve().parents[2] / "scenarios"


class NoFacts:
    """Ignores the inbox (like the baseline). Used to measure how much reading the messages is worth."""
    name = "nofacts"

    def facts(self, briefing):
        return []


class TruthFacts:
    """Oracle: the exact events from the scenario file, revealed only once announced. Upper bound for the parser."""
    name = "truth"

    def __init__(self, scenario):
        p = Path(scenario)
        self.sc = json.loads((p if p.exists() else SCEN_DIR / p.name).read_text())
        self.seen = {}

    def facts(self, briefing):
        out = []
        for e in self.sc["events"]:
            if e["announce_day"] <= briefing["day"] and e.get("message"):
                f = expected_facts(e)
                f.update(announced_day=e["announce_day"], source="truth", confidence=1.0, ref=e["id"], text=e["message"]["text"])
                out.append(f)
        return out
