"""Planning service core (no web code here): one shared planner for many planners/viewers.

- One worker thread runs replans from a queue (planning touches shared state; one at a time keeps it consistent).
- Replan requests are COALESCED: if one is already waiting, new triggers join it (an event storm = one replan).
- Every replan has a deadline; LLM calls have their own timeout and fall back to the rule parser; if the engine
  itself fails, the baseline rule produces the plan (graceful degradation).
- Keeps the previous plan for before/after, a change log, approvals and latency metrics."""
import copy
import json
import queue
import threading
import time
import traceback
import uuid
from collections import deque
from pathlib import Path

from ..ai.explainer import Explainer
from ..ai.llm import LLM, load_env
from ..ai.parser import LLMFacts
from ..client import HttpClient
from ..engine.history import History
from ..engine.planner import plan_day
from ..engine.validator import validate
from ..policies.baseline import BaselinePolicy

ROOT = Path(__file__).resolve().parents[2]
REPLAN_DEADLINE_S = float(__import__('os').getenv('REPLAN_DEADLINE_S', '25'))
TARGET_REPLAN_S = 10


def _pct(xs, p):
    xs = sorted(xs)
    return round(xs[min(len(xs) - 1, int(p * len(xs)))], 2) if xs else None


class PlanningService:
    def __init__(self, sim_url=None, client=None, explain=True, approval_mode="human"):
        load_env()
        import os
        self.client = client or HttpClient(sim_url or os.getenv("SIM_URL", "http://127.0.0.1:8090"))
        self.approval_mode = os.getenv("APPROVAL_MODE", approval_mode)   # human | auto (unattended tests)
        self.llm = LLM()
        self.hist = History()
        self.facts = LLMFacts(llm=self.llm)
        self.explainer = Explainer(self.llm) if explain else None
        self.master = None
        self.lock = threading.RLock()
        self.q = queue.Queue(maxsize=50)
        self.pending = None                   # job id waiting in the queue (for coalescing)
        self.jobs = {}
        self.current = None                   # latest plan result
        self.previous = None                  # plan before the latest re-plan (for before/after)
        self.prev_briefing = None
        self.changes = deque(maxlen=300)      # what changed and why
        self.decisions = {}                   # approval id -> approved | rejected
        self.submitted = {}                   # day -> submission record
        self.metrics = dict(replans=0, replan_s=deque(maxlen=200), fallbacks=0, errors=0, coalesced=0, rejected_full=0,
                            submits=0, started=time.time())
        threading.Thread(target=self._worker, daemon=True).start()

    # ---------------- queue
    def request_replan(self, reason, wait=False, timeout=REPLAN_DEADLINE_S):
        with self.lock:
            if self.pending and self.jobs[self.pending]["status"] == "queued":
                self.jobs[self.pending]["reasons"].append(reason)
                self.metrics["coalesced"] += 1
                jid = self.pending
            else:
                jid = uuid.uuid4().hex[:8]
                self.jobs[jid] = dict(id=jid, status="queued", reasons=[reason], queued_at=time.time(), done=threading.Event())
                try:
                    self.q.put_nowait(jid)
                except queue.Full:
                    self.metrics["rejected_full"] += 1
                    self.jobs[jid].update(status="rejected", error="queue full")
                    return self.job(jid)
                self.pending = jid
        if wait:
            self.jobs[jid]["done"].wait(timeout)
        return self.job(jid)

    def job(self, jid):
        j = self.jobs.get(jid)
        return None if j is None else {k: v for k, v in j.items() if k != "done"}

    def _worker(self):
        while True:
            jid = self.q.get()
            with self.lock:
                if self.pending == jid:
                    self.pending = None
                j = self.jobs[jid]
                j.update(status="running", started_at=time.time())
            box = {}

            def _run():
                try:
                    box["res"] = self.replan(j["reasons"])
                except Exception as e:  # noqa: BLE001
                    box["err"] = e
                    box["trace"] = traceback.format_exc()[-800:]

            th = threading.Thread(target=_run, daemon=True)
            th.start()
            th.join(REPLAN_DEADLINE_S)
            if th.is_alive():
                # deadline passed (e.g. LLM very slow): publish the safe baseline plan now, full plan replaces it when ready
                self.metrics["deadline_fallbacks"] = self.metrics.get("deadline_fallbacks", 0) + 1
                try:
                    fb = self._fallback_result(f"re-plan exceeded the {REPLAN_DEADLINE_S}s deadline")
                    j.update(status="deadline-fallback", seconds=REPLAN_DEADLINE_S, day=fb["day"], fallback=True)
                except Exception as e:  # noqa: BLE001
                    j.update(status="error", error=f"deadline and fallback failed: {e}")
                th.join()                         # keep one replan at a time; the full result then replaces the fallback
            elif "err" in box:
                self.metrics["errors"] += 1
                j.update(status="error", error=f"{type(box['err']).__name__}: {box['err']}", trace=box.get("trace"))
            else:
                res = box["res"]
                j.update(status="done", seconds=res["replan_seconds"], day=res["day"], fallback=res["used_fallback"])
            j["finished_at"] = time.time()
            j["done"].set()

    def _fallback_result(self, why):
        """Safe plan from the baseline rule (no LLM, no look-ahead), published immediately."""
        self._ensure_master()
        b = self.client.briefing()
        plan, issues = validate(BaselinePolicy(self.master).plan(b), self.master, b)
        res = dict(day=b["day"], plan=plan, issues=[why] + issues, used_fallback=True, orders=[], stations=[], materials=[],
                   purchases=[], facts=[], forecast=dict(late_cost=0, ot_cost=0, expedite_cost=0), approvals=[],
                   flags=[dict(level="approve", kind="fallback", text=f"{why}: baseline rule plan shown until the full plan is ready.")],
                   explanations=[f"{why}; baseline rule plan in use."], briefing=dict(day=b["day"], clock=b.get("clock"),
                   cost_so_far=b.get("cost_so_far"), inbox=b.get("inbox", [])), reasons=[why], replan_seconds=REPLAN_DEADLINE_S,
                   replan_target_s=TARGET_REPLAN_S, generated_at=time.time())
        with self.lock:
            self.previous, self.current = self.current, res
            self.metrics["fallbacks"] += 1
        return res

    # ---------------- planning
    STATE_FILE = ROOT / "eval" / "state" / "service_state.json"

    def _ensure_master(self):
        if self.master is None:
            self.master = self.client.master()
            self.facts.bind(self.master)
            self._load_state()

    def _save_state(self, day):
        """Persist what was learned from messages + decisions, so a service restart does not forget earlier days."""
        try:
            self.STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = dict(day=day, store=self.facts.store, approved=sorted(self.facts.approved), rejected=sorted(self.facts.rejected),
                        decisions=self.decisions)
            tmp = self.STATE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, default=str), encoding="utf-8")
            tmp.replace(self.STATE_FILE)
        except OSError:
            pass

    def _load_state(self):
        try:
            data = json.loads(self.STATE_FILE.read_text(encoding="utf-8"))
            if data.get("day", 0) > self.client.briefing()["day"]:
                return                      # simulator was reset to an earlier day: saved state belongs to another run
            self.facts.store.update(data.get("store", {}))
            self.facts.approved |= set(data.get("approved", []))
            self.facts.rejected |= set(data.get("rejected", []))
            self.decisions.update(data.get("decisions", {}))
            self.changes.appendleft(dict(kind="restart", day=data.get("day"), at=time.time(),
                                         text=f"Service restarted - reloaded {len(data.get('store', {}))} earlier messages and "
                                              f"{len(data.get('decisions', {}))} decisions from disk"))
        except (OSError, ValueError, KeyError):
            pass

    def reset_state(self):
        """Simulator reset: forget everything (new scenario)."""
        with self.lock:
            self.current = self.previous = self.prev_briefing = None
            self.facts.store.clear(); self.facts.approved.clear(); self.facts.rejected.clear()
            self.decisions.clear(); self.submitted.clear(); self.changes.clear()
            try:
                self.STATE_FILE.unlink()
            except OSError:
                pass

    def replan(self, reasons=("manual",)):
        t0 = time.perf_counter()
        self._ensure_master()
        b = self.client.briefing()
        if b.get("finished"):
            raise RuntimeError("scenario finished")
        t_parse = time.perf_counter()
        new_msgs = self.facts.ingest(b)
        parse_s = time.perf_counter() - t_parse
        facts = self.facts.facts(b)
        fallback = BaselinePolicy(self.master)
        try:
            res = plan_day(self.master, b, facts, self.hist, client=self.client, fallback=fallback)
        except Exception as e:  # noqa: BLE001 - engine bug must not stop the factory
            self.metrics["fallbacks"] += 1
            plan, issues = validate(fallback.plan(b), self.master, b)
            res = dict(day=b["day"], plan=plan, issues=[f"engine error {type(e).__name__}: {e}"] + issues, used_fallback=True,
                       orders=[], stations=[], materials=[], purchases=[], facts=facts, flags=[dict(level="approve", kind="fallback",
                       text="Engine failed - baseline rule plan. Check before submitting.")], explanations=["Engine failed; baseline plan used."],
                       forecast=dict(late_cost=0, ot_cost=0, expedite_cost=0))
        res["briefing"] = dict(day=b["day"], clock=b.get("clock"), cost_so_far=b.get("cost_so_far"), inbox=b.get("inbox", []))
        res["approvals"] = self._approval_items(res)
        change_list = self._changes(b, new_msgs, res)
        # Publish the plan NOW with the code-written reasons (always correct); the LLM briefing follows in the background
        # and replaces the text when ready - the planner never waits for wording (keeps re-plan < 10 s target).
        res["briefing_text"] = dict(headline=res["explanations"][0], summary=" ".join(res["explanations"][1:4]),
                                    changes=[c["text"] for c in change_list][:8],
                                    approvals=[f["text"] for f in res.get("flags", []) if f["level"] == "approve"][:8],
                                    source="code (LLM briefing on its way)", hallucinations=[])
        res["reasons"] = list(reasons)
        res["parse_seconds"] = round(parse_s, 3)
        res["replan_seconds"] = round(time.perf_counter() - t0, 3)
        if self.explainer:
            def _brief(r=res, ch=[dict(text=c["text"]) for c in change_list], t=time.perf_counter()):
                bt = self.explainer.explain(r, ch)
                bt["seconds_after_plan"] = round(time.perf_counter() - t, 2)
                r["briefing_text"] = bt
                self.metrics.setdefault("briefing_s", deque(maxlen=200)).append(bt["seconds_after_plan"])
            threading.Thread(target=_brief, daemon=True).start()
        res["replan_target_s"] = TARGET_REPLAN_S
        res["generated_at"] = time.time()
        self._save_state(res["day"])
        with self.lock:
            if self.current and self.current["day"] == res["day"]:
                self.previous = self.current
            elif self.current:
                self.previous = self.current
            self.current = res
            self.prev_briefing = b
            self.metrics["replans"] += 1
            self.metrics["replan_s"].append(res["replan_seconds"])
            if res.get("used_fallback"):
                self.metrics["fallbacks"] += 1
        return res

    def _approval_items(self, res):
        items = []
        for i, b in enumerate(res.get("purchases", [])):
            if b.get("expedite") or b.get("needs_approval"):
                items.append(dict(id=f"d{res['day']}-buy-{b['material']}-{'exp' if b['expedite'] else 'big'}", kind="purchase",
                                  text=f"{'EXPEDITE ' if b['expedite'] else ''}{b['qty']} {b['material']} from {b['supplier']} "
                                       f"(RM {b['value']:,.0f}{', premium RM ' + format(b['premium'], ',.0f') if b['expedite'] else ''})",
                                  reason=b["reason"], material=b["material"], expedite=b["expedite"]))
        ot = sum(res["plan"]["overtime"].values())
        if ot >= 240:
            items.append(dict(id=f"d{res['day']}-overtime", kind="overtime", text=f"{ot} min overtime (RM {ot * 3:,.0f})",
                              reason="reduces forecast late penalties by more than it costs"))
        for f in res.get("facts", []):
            if f.get("quarantined") or f.get("type") == "flag_only":
                items.append(dict(id=f"msg-{f.get('message_id')}", kind="message", text=f"Suspicious message {f.get('message_id')}: "
                                  f"{str(f.get('text'))[:160]}", reason=f.get("note", ""), message_id=f.get("message_id")))
        for it in items:
            it["decision"] = self.decisions.get(it["id"], "pending")
        return items

    def _changes(self, b, new_msgs, res):
        out = []
        day = b["day"]
        prev = {o["id"]: o for o in (self.prev_briefing or {}).get("orders", [])} if self.prev_briefing else {}
        if not self.prev_briefing:
            for o in b["orders"]:
                if o["received_day"] == day:
                    out.append(dict(kind="new_order", text=f"New {'RUSH ' if o.get('rush') else ''}order {o['id']}: {o['qty']} {o['product']} "
                                                           f"due day {o['due']} (RM {o['penalty_per_day']}/day late)"))
        if self.prev_briefing:
            for o in b["orders"]:
                p = prev.get(o["id"])
                if p is None and o["received_day"] >= day - 1:
                    out.append(dict(kind="new_order", text=f"New {'RUSH ' if o.get('rush') else ''}order {o['id']}: {o['qty']} {o['product']} "
                                                           f"due day {o['due']} (RM {o['penalty_per_day']}/day late)"))
                elif p and (p["qty"] != o["qty"] or p["due"] != o["due"]):
                    out.append(dict(kind="changed_order", text=f"Order {o['id']} changed: qty {p['qty']}->{o['qty']}, due {p['due']}->{o['due']}"))
            ids = {o["id"] for o in b["orders"]}
            for oid, p in prev.items():
                if oid not in ids and p["wip"][list(p["wip"])[-1]] < p["qty"]:
                    out.append(dict(kind="removed_order", text=f"Order {oid} no longer open (cancelled or completed)"))
        for r in new_msgs:
            for f in r["facts"]:
                t = f["type"]
                txt = {"breakdown": lambda f: f"{f['station']} capacity loss days {f['start_day']}-{f['end_day']}: {f['loss_min_by_day']} min",
                       "supplier_delay": lambda f: f"{f['supplier']} deliveries due day {f['arrival_from_day']}-{f['arrival_to_day'] if f['arrival_to_day'] < 999 else 'on'} +{f['delay_days']} days",
                       "bom_change": lambda f: f"ECN {f['product']}: {f['remove_material']} -> {f['add_qty']} x {f['add_material']} from day {f['effective_day']}",
                       "quality_hold": lambda f: f"Quality hold {f['qty']} {f['material']} on day {f['day']}",
                       "yield_drop": lambda f: f"Yield drop {f['station']} {f.get('product') or 'all products'} scrap {f['scrap_rate']:.0%} days {f['start_day']}-{f['end_day']}",
                       "suspicious": lambda f: f"Suspicious message QUARANTINED (not used): {str(f.get('text', ''))[:90]}",
                       "new_order": lambda f: f"{'RUSH ' if f.get('rush') else ''}order {f.get('order_id')} from message: {f.get('qty') or '?'} {f.get('product') or ''} due day {f.get('due_day') or '?'}",
                       "change_order": lambda f: f"Order {f.get('order_id')} " + ("CANCELLED" if f.get('cancel') else "changed: " + ", ".join(
                           x for x in ([f"qty -> {f['new_qty']}"] if f.get('new_qty') is not None else []) + ([f"due -> day {f['new_due']}"] if f.get('new_due') is not None else [])) ) + " (from message)",
                       }.get("suspicious" if f.get("quarantined") else t, lambda f: f"{t}: {f.get('note', '')}")(f)
                out.append(dict(kind=t, message_id=f.get("message_id"), text=txt, source=f.get("source"),
                                confidence=f.get("confidence"), needs_human=f.get("needs_human"), quarantined=f.get("quarantined"),
                                message=str(f.get("text", ""))[:300]))
        if self.current and self.current["day"] == day:
            before, after = self.current["forecast"]["late_cost"], res["forecast"]["late_cost"]
            out.append(dict(kind="effect", text=f"Re-plan: forecast late penalties RM {before:,.0f} -> RM {after:,.0f}"))
        for c in out:
            c.update(day=day, at=time.time())
            self.changes.appendleft(c)
        return out

    # ---------------- approvals and submit
    def decide(self, item_id, decision, user):
        if decision not in ("approved", "rejected"):
            raise ValueError("decision must be approved or rejected")
        self.decisions[item_id] = decision
        if self.current:
            self._save_state(self.current["day"])
        if item_id.startswith("msg-"):
            mid = item_id[4:]
            (self.facts.approved if decision == "approved" else self.facts.rejected).add(mid)
        self.changes.appendleft(dict(kind="decision", day=self.current["day"] if self.current else None, at=time.time(),
                                     text=f"{user} {decision} {item_id}"))
        return dict(id=item_id, decision=decision)

    def final_plan(self):
        """Plan to send: unapproved approval items are left out (safe default = no extra spend)."""
        res = self.current
        plan = copy.deepcopy(res["plan"])
        dropped = []
        for it in res["approvals"]:
            ok = self.approval_mode == "auto" or self.decisions.get(it["id"]) == "approved"
            if ok:
                continue
            if it["kind"] == "purchase":
                before = len(plan["purchases"])
                plan["purchases"] = [p for p in plan["purchases"] if not (p["material"] == it["material"] and p["expedite"] == it["expedite"])]
                if len(plan["purchases"]) < before:
                    dropped.append(it["id"])
            elif it["kind"] == "overtime":
                plan["overtime"] = {s: v for s, v in plan["overtime"].items() if v < 120}
                dropped.append(it["id"])
        return plan, dropped

    def submit(self, user):
        with self.lock:
            if not self.current:
                raise RuntimeError("no plan yet")
            plan, dropped = self.final_plan()
            plan, issues = validate(plan, self.master, self.prev_briefing)
            res = self.client.submit(plan)
            rec = dict(day=plan["day"], by=user, at=time.time(), dropped_unapproved=dropped, issues=issues,
                       runs=len(plan["runs"]), purchases=len(plan["purchases"]), overtime=plan["overtime"], result=res)
            self.submitted[plan["day"]] = rec
            self.metrics["submits"] += 1
            self.changes.appendleft(dict(kind="submit", day=plan["day"], at=time.time(),
                                         text=f"{user} submitted day {plan['day']} plan" + (f" (left out unapproved: {', '.join(dropped)})" if dropped else "")))
            return rec

    # ---------------- views
    def version(self):
        """Tiny fingerprint so dashboards redraw only when something changed (not on a timer)."""
        cur = self.current
        return dict(day=cur["day"] if cur else None, generated_at=cur.get("generated_at") if cur else None,
                    briefing=(cur.get("briefing_text") or {}).get("source") if cur else None,
                    changes=len(self.changes), decisions=len(self.decisions), submitted=len(self.submitted))

    def state(self):
        with self.lock:
            cur, prev = self.current, self.previous
            if cur:
                for it in cur.get("approvals", []):          # show decisions made after the plan was computed
                    it["decision"] = self.decisions.get(it["id"], "pending")
            return dict(current=_public(cur), previous=_public(prev), diff=diff(prev, cur), changes=list(self.changes)[:80],
                        metrics=self.get_metrics(), submitted=self.submitted.get(cur["day"]) if cur else None,
                        approval_mode=self.approval_mode)

    def get_metrics(self):
        m = self.metrics
        xs = list(m["replan_s"])
        from ..ai.llm import TRACE as traces
        llm = dict(calls=0, failures=0, cost_usd=0.0, tokens_in=0, tokens_out=0)
        if traces.exists():
            for line in traces.read_text(encoding="utf-8").splitlines()[-2000:]:
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                llm["calls"] += 1
                llm["failures"] += 0 if r.get("ok") else 1
                llm["cost_usd"] += r.get("cost_usd", 0) or 0
                llm["tokens_in"] += r.get("tokens_in", 0) or 0
                llm["tokens_out"] += r.get("tokens_out", 0) or 0
        llm["cost_usd"] = round(llm["cost_usd"], 4)
        bs = list(m.get("briefing_s", []))
        return dict(replans=m["replans"], replan_p50_s=_pct(xs, .5), replan_p95_s=_pct(xs, .95), replan_max_s=max(xs) if xs else None,
                    briefing_after_plan_p95_s=_pct(bs, .95),
                    target_s=TARGET_REPLAN_S, deadline_s=REPLAN_DEADLINE_S, deadline_fallbacks=m.get("deadline_fallbacks", 0),
                    fallbacks=m["fallbacks"], errors=m["errors"], coalesced=m["coalesced"],
                    queue_len=self.q.qsize(), rejected_full=m["rejected_full"], submits=m["submits"], llm=llm,
                    llm_enabled=not self.llm.disabled, uptime_s=round(time.time() - m["started"]))


def _public(res):
    if not res:
        return None
    return {k: v for k, v in res.items() if k not in ("dry_run",)}


def diff(prev, cur):
    """Before/after of a re-plan: runs per station, overtime, purchases, order risk."""
    if not prev or not cur:
        return None
    def runs(r):
        return {(x["order"], x["station"]): x["qty"] for x in r["plan"]["runs"]}
    a, b = runs(prev), runs(cur)
    rows = []
    for k in sorted(set(a) | set(b), key=lambda k: (k[1], k[0])):
        if a.get(k) != b.get(k):
            rows.append(dict(order=k[0], station=k[1], before=a.get(k, 0), after=b.get(k, 0)))
    pa = {(p["material"], p["expedite"]): p["qty"] for p in prev["plan"]["purchases"]}
    pb = {(p["material"], p["expedite"]): p["qty"] for p in cur["plan"]["purchases"]}
    buys = [dict(material=k[0], expedite=k[1], before=pa.get(k, 0), after=pb.get(k, 0)) for k in sorted(set(pa) | set(pb)) if pa.get(k) != pb.get(k)]
    ra = {o["id"]: o for o in prev.get("orders", [])}
    risk = [dict(order=o["id"], before=ra[o["id"]]["projected_late_days"] if o["id"] in ra else None, after=o["projected_late_days"])
            for o in cur.get("orders", []) if o["id"] not in ra or ra[o["id"]]["projected_late_days"] != o["projected_late_days"]]
    return dict(same_day=prev["day"] == cur["day"], runs=rows, overtime=dict(before=prev["plan"]["overtime"], after=cur["plan"]["overtime"]),
                purchases=buys, risk=risk,
                late_cost=dict(before=prev["forecast"]["late_cost"], after=cur["forecast"]["late_cost"]))
