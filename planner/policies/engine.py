"""The engine as a runner policy. The facts provider decides where message knowledge comes from:
NoFacts (ignore inbox), TruthFacts (answer key, upper bound), or the LLM parser (Step 3)."""
from ..engine.history import History
from ..engine.planner import plan_day
from .baseline import BaselinePolicy


class EnginePolicy:
    def __init__(self, master, facts_provider, client=None, history=None, explain=False):
        self.m = master
        self.facts = facts_provider
        self.client = client
        self.hist = history or History()
        self.fallback = BaselinePolicy(master)
        self.name = f"engine-{facts_provider.name}"
        self.last = None
        self.log = []
        self.explainer = None
        if explain:
            from ..ai.explainer import Explainer
            self.explainer = Explainer(getattr(facts_provider, "llm", None))

    def plan(self, briefing):
        facts = self.facts.facts(briefing)
        self.last = plan_day(self.m, briefing, facts, self.hist, client=self.client, fallback=self.fallback)
        rec = dict(day=briefing["day"], plan_ms=self.last["plan_ms"], flags=len(self.last["flags"]),
                   forecast=self.last["forecast"], fallback=self.last["used_fallback"], facts=len(facts))
        if self.explainer:
            changes = [dict(text=f"{f['type']} ({f.get('message_id')}): {f.get('text', '')[:160]}") for f in facts
                       if f.get("announced_day") == briefing["day"]]
            ex = self.explainer.explain(self.last, changes)
            self.last["briefing_text"] = ex
            rec.update(explainer=ex["source"], hallucinations=len(ex.get("hallucinations", [])))
        self.log.append(rec)
        return self.last["plan"]
