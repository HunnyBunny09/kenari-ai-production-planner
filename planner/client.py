"""Clients for the factory simulator.

HttpClient  - talks to a running simulator (python app/server.py), used for live runs and the demo.
LocalClient - runs the simulator inside this Python process (no server needed), used for fast offline
              evaluation: a full 25-day scenario takes a few seconds.
Both expose the same methods, so the planner does not care which one it uses."""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
SCENARIO_DIR = ROOT / "scenarios"


class SimError(Exception):
    """The simulator refused a request (wrong day, plan already submitted, ...)."""


class HttpClient:
    def __init__(self, base="http://127.0.0.1:8090", timeout=30):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _call(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise SimError(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}") from e

    def master(self):
        return self._call("/master")

    def briefing(self):
        return self._call("/briefing")

    def submit(self, plan, dry_run=False):
        return self._call("/plan?dry_run=1" if dry_run else "/plan", plan)

    def report(self):
        return self._call("/report")

    def reset(self, scenario):
        return self._call("/reset", {"scenario": scenario})

    def clock(self):
        return self._call("/clock")

    def inject(self, event):
        return self._call("/inject", event)


class LocalClient(HttpClient):
    """Same API, but calls the Flask app in-process through its test client."""

    def __init__(self, scenario=None):
        os.environ.setdefault("ALLOW_RESET", "1")
        os.environ.setdefault("MODE", "manual")
        if str(APP_DIR) not in sys.path:
            sys.path.insert(0, str(APP_DIR))
        import server  # the simulator's own Flask app (unchanged)
        self._app = server.app.test_client()
        if scenario:
            self.reset(scenario)

    def _call(self, path, body=None):
        r = self._app.post(path, json=body) if body is not None else self._app.get(path)
        if r.status_code >= 400:
            raise SimError(f"HTTP {r.status_code}: {r.get_data(as_text=True)[:300]}")
        return r.get_json()
