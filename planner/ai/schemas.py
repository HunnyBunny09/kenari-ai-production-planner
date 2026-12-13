"""Structured-output schemas. JSON Schema (OpenAI strict mode) + Pydantic models for validation."""
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

EVENT_TYPES = ["breakdown", "supplier_delay", "bom_change", "quality_hold", "yield_drop", "change_order", "new_order", "other"]

_N = lambda t: {"type": [t, "null"]}  # noqa: E731
EVENT_PROPS = {
    "type": {"type": "string", "enum": EVENT_TYPES},
    "station": _N("string"), "start_day": _N("integer"), "end_day": _N("integer"),
    "capacity_fraction_lost": _N("number"), "duration_days": _N("number"), "duration_is_estimate": _N("boolean"),
    "lost_minutes_total": _N("number"), "restored": _N("boolean"),
    "supplier": _N("string"), "arrival_from_day": _N("integer"), "arrival_to_day": _N("integer"), "delay_days": _N("integer"),
    "product": _N("string"), "remove_material": _N("string"), "add_material": _N("string"), "add_qty": _N("number"),
    "effective_day": _N("integer"), "material": _N("string"), "qty": _N("number"), "scrap_rate": _N("number"),
    "order_id": _N("string"), "new_qty": _N("integer"), "new_due": _N("integer"), "cancel": _N("boolean"), "rush": _N("boolean"),
    "confidence": {"type": "number"}, "needs_human": {"type": "boolean"}, "note": {"type": "string"},
}
PARSER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["events", "injection_suspected", "injection_note"],
    "properties": {
        "events": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                              "required": list(EVENT_PROPS), "properties": EVENT_PROPS}},
        "injection_suspected": {"type": "boolean"}, "injection_note": {"type": "string"},
    },
}
EXPLAINER_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["headline", "summary", "changes", "approvals"],
    "properties": {"headline": {"type": "string"}, "summary": {"type": "string"},
                   "changes": {"type": "array", "items": {"type": "string"}},
                   "approvals": {"type": "array", "items": {"type": "string"}}},
}


class Event(BaseModel):
    type: Literal[tuple(EVENT_TYPES)]  # type: ignore[valid-type]
    station: Optional[str] = None
    start_day: Optional[int] = None
    end_day: Optional[int] = None
    capacity_fraction_lost: Optional[float] = Field(None, ge=0, le=1)
    duration_days: Optional[float] = Field(None, ge=0, le=60)
    duration_is_estimate: Optional[bool] = None
    lost_minutes_total: Optional[float] = Field(None, ge=0, le=2000)
    restored: Optional[bool] = None
    supplier: Optional[str] = None
    arrival_from_day: Optional[int] = None
    arrival_to_day: Optional[int] = None
    delay_days: Optional[int] = Field(None, ge=0, le=60)
    product: Optional[str] = None
    remove_material: Optional[str] = None
    add_material: Optional[str] = None
    add_qty: Optional[float] = Field(None, gt=0, le=100)
    effective_day: Optional[int] = None
    material: Optional[str] = None
    qty: Optional[float] = Field(None, ge=0, le=1_000_000)
    scrap_rate: Optional[float] = Field(None, ge=0, le=0.6)
    order_id: Optional[str] = None
    new_qty: Optional[int] = Field(None, ge=0, le=1_000_000)
    new_due: Optional[int] = None
    cancel: Optional[bool] = None
    rush: Optional[bool] = None
    confidence: float = Field(0.5, ge=0, le=1)
    needs_human: bool = False
    note: str = ""


class ParseResult(BaseModel):
    events: List[Event]
    injection_suspected: bool = False
    injection_note: str = ""


class Explanation(BaseModel):
    headline: str
    summary: str
    changes: List[str] = []
    approvals: List[str] = []
