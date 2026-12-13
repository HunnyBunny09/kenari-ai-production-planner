"""Planning service API (FastAPI).

    uvicorn planner.service.app:app --port 8100

Security : every call needs header X-API-Key; keys and roles come from PLANNER_API_KEYS in .env
           (viewer = read only, planner = replan / approve / submit). Per-key rate limit. Secrets never returned.
Load     : replans go through one queue with coalescing and deadlines (core.py); reads are served from the last
           computed state (no recomputation per viewer).
Live     : a background thread listens to the simulator's /events/stream; day_started / event_injected trigger a
           replan automatically. In auto-clock mode the plan is submitted before the day ends if nobody did."""
import json
import os
import threading
import time
import urllib.request
from collections import defaultdict, deque

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ..ai.llm import load_env
from .core import PlanningService

load_env()
KEYS = {}
for pair in os.getenv("PLANNER_API_KEYS", "").split(","):
    if ":" in pair:
        k, role = pair.strip().split(":", 1)
        KEYS[k] = role
RATE = int(os.getenv("RATE_LIMIT_PER_MIN", "120"))
AUTO_SUBMIT_AT = float(os.getenv("AUTO_SUBMIT_AT_FRACTION", "0.8"))   # submit when 80% of the simulated day has passed
_hits = defaultdict(deque)

app = FastAPI(title="Kenari planner service", version="1.0")
svc = PlanningService()


def auth(x_api_key: str = Header(default="")):
    role = KEYS.get(x_api_key)
    if not role:
        raise HTTPException(401, "missing or invalid X-API-Key")
    q = _hits[x_api_key]
    now = time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= RATE:
        raise HTTPException(429, "rate limit exceeded")
    q.append(now)
    return dict(key=x_api_key[:6] + "...", role=role)


def planner_only(user=Depends(auth)):
    if user["role"] != "planner":
        raise HTTPException(403, "planner role required")
    return user


class Decision(BaseModel):
    item_id: str
    decision: str


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    return JSONResponse(status_code=500, content=dict(error=type(exc).__name__, detail=str(exc)[:300]))


@app.get("/health")
def health():
    return dict(ok=True, llm_enabled=not svc.llm.disabled, model=svc.llm.model, has_plan=svc.current is not None)


@app.get("/state")
def state(user=Depends(auth)):
    if svc.current is None:
        svc.request_replan("first view", wait=True)
    return svc.state()


@app.get("/version")
def version(user=Depends(auth)):
    return svc.version()


@app.get("/clock")
def clock(user=Depends(auth)):
    return svc.client.clock()


@app.get("/whoami")
def whoami(user=Depends(auth)):
    return user


@app.get("/metrics")
def metrics(user=Depends(auth)):
    return svc.get_metrics()


@app.post("/replan")
def replan(wait: bool = True, user=Depends(planner_only)):
    return svc.request_replan(f"manual by {user['key']}", wait=wait)


@app.get("/jobs/{jid}")
def job(jid: str, user=Depends(auth)):
    j = svc.job(jid)
    if not j:
        raise HTTPException(404, "no such job")
    return j


@app.post("/decide")
def decide(d: Decision, user=Depends(planner_only)):
    try:
        out = svc.decide(d.item_id, d.decision, user["key"])
    except ValueError as e:
        raise HTTPException(400, str(e))
    if d.item_id.startswith("msg-"):
        svc.request_replan(f"message decision {d.item_id}", wait=True)
    return out


@app.post("/submit")
def submit(user=Depends(planner_only)):
    try:
        return svc.submit(user["key"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(409, f"{type(e).__name__}: {e}")


@app.post("/inject")
def inject(event: dict, user=Depends(planner_only)):
    """Practice helper: forward an event to the simulator (it then triggers a replan through the event stream)."""
    return svc.client.inject(event)


def _listen():
    """Follow the simulator's server-sent events; reconnect forever."""
    url = svc.client.base + "/events/stream"
    while True:
        try:
            with urllib.request.urlopen(url, timeout=60) as r:
                ev = None
                for raw in r:
                    line = raw.decode("utf-8", "replace").strip()
                    if line.startswith("event:"):
                        ev = line[6:].strip()
                    elif line.startswith("data:") and ev in ("day_started", "event_injected", "reset"):
                        data = json.loads(line[5:] or "{}")
                        if ev == "reset":
                            svc.reset_state()
                        if not data.get("finished"):
                            svc.request_replan(f"{ev} {data}")
        except Exception:  # noqa: BLE001 - simulator not up yet / restarted
            time.sleep(2)


def _auto_submitter():
    """Auto-clock mode: if nobody submitted by AUTO_SUBMIT_AT of the day, submit the latest plan
    (unapproved approval items are left out), so the factory never runs idle."""
    while True:
        time.sleep(1)
        try:
            cur = svc.current
            if not cur or cur["day"] in svc.submitted:
                continue
            clk = svc.client.clock()
            if clk.get("mode") != "auto" or clk.get("paused") or clk.get("plan_submitted_today") or clk.get("finished"):
                continue
            left, total = clk.get("seconds_left_in_day"), clk.get("day_seconds")
            if left is not None and total and left <= total * (1 - AUTO_SUBMIT_AT) and clk["day"] == cur["day"]:
                svc.submit("auto-submitter")
        except Exception:  # noqa: BLE001
            pass


@app.on_event("startup")
def _start():
    threading.Thread(target=_listen, daemon=True).start()
    threading.Thread(target=_auto_submitter, daemon=True).start()
