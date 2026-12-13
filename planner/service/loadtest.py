"""Load test: many planners/viewers reading the state + bursts of events at the same time.

    python -m planner.service.loadtest --viewers 20 --seconds 20 --events 10
Needs the simulator (8090, ALLOW_RESET=1) and the service (8100) running. Writes eval/results/loadtest.json"""
import argparse
import json
import statistics
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def call(url, key, body=None, method=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 method=method or ("POST" if body is not None else "GET"),
                                 headers={"Content-Type": "application/json", "X-API-Key": key})
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
            code = r.status
    except urllib.error.HTTPError as e:
        code = e.code
    except Exception:  # noqa: BLE001
        code = 0
    return code, (time.perf_counter() - t) * 1000


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--service", default="http://127.0.0.1:8100")
    ap.add_argument("--viewers", type=int, default=20)
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--events", type=int, default=10)
    ap.add_argument("--planner-key", default="kenari-planner-2026")
    ap.add_argument("--viewer-key", default="kenari-viewer-2026")
    a = ap.parse_args()
    lat, codes, stop = [], [], time.time() + a.seconds
    lock = threading.Lock()

    def viewer():
        while time.time() < stop:
            c, ms = call(a.service + "/state", a.viewer_key)
            with lock:
                lat.append(ms)
                codes.append(c)
            time.sleep(0.2)

    def eventer():
        for i in range(a.events):
            ev = {"type": "breakdown", "station": "S3", "loss": {"99": 0},
                  "message": {"text": f"Load test note {i}: S3 minor jam cleared, no capacity lost.", "from": "loadtest", "channel": "MES"}}
            call(a.service + "/inject", a.planner_key, ev)
            time.sleep(a.seconds / max(1, a.events) / 2)

    ts = [threading.Thread(target=viewer) for _ in range(a.viewers)] + [threading.Thread(target=eventer)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    time.sleep(3)
    _, _ = call(a.service + "/metrics", a.viewer_key)
    req = urllib.request.Request(a.service + "/metrics", headers={"X-API-Key": a.viewer_key})
    m = json.load(urllib.request.urlopen(req, timeout=30))
    ok = [x for x, c in zip(lat, codes) if c == 200]
    out = dict(viewers=a.viewers, seconds=a.seconds, events=a.events, requests=len(lat),
               ok_pct=round(100 * len(ok) / max(1, len(lat)), 1), codes={str(c): codes.count(c) for c in set(codes)},
               read_latency_ms=dict(p50=round(statistics.median(ok), 1) if ok else None,
                                    p95=round(sorted(ok)[int(.95 * len(ok))], 1) if ok else None),
               service_metrics=m)
    (ROOT / "eval" / "results" / "loadtest.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
