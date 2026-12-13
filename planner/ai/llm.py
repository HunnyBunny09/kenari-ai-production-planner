"""LLM harness: one place for every model call.

- Structured output (JSON schema, strict) + Pydantic validation; invalid output = retry
- Timeout per call, retries with exponential backoff, then the caller falls back to rules
- Cache (same prompt version + model + input -> same answer, no second payment)
- Trace of every call to eval/traces/llm_calls.jsonl: purpose, prompt version, model, latency, tokens, cost, outcome
- Prompts are versioned files in prompts/ (parser_v1.md ...); the version is part of the cache key and the trace"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMPTS = Path(__file__).resolve().parent / "prompts"
TRACE = Path(os.getenv("LLM_TRACE_FILE", ROOT / "eval" / "traces" / "llm_calls.jsonl"))
CACHE = Path(os.getenv("LLM_CACHE_FILE", ROOT / "eval" / "cache" / "llm_cache.json"))
PRICES = {  # USD per 1M tokens (input, output) - OpenAI list prices; update when they change
    "gpt-4o-mini": (0.15, 0.60), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1-nano": (0.10, 0.40), "gpt-5-mini": (0.25, 2.00),
    "gpt-5-nano": (0.05, 0.40), "gpt-4o": (2.50, 10.00), "gpt-4.1": (2.00, 8.00),
    "gpt-6-luna": (0.10, 0.50), "gpt-6-sol": (2.00, 10.00),
}
_lock = threading.Lock()


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def prompt(name):
    """name like 'parser_v1' -> (text, version)."""
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8"), name


class LLMUnavailable(Exception):
    pass


class LLM:
    def __init__(self, model=None, timeout=20, retries=3):
        load_env()
        self.model = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
        self.timeout, self.retries = timeout, retries
        self.key = os.getenv("OPENAI_API_KEY", "")
        self._client = None
        self._cache = {}
        if CACHE.exists():
            try:
                self._cache = json.loads(CACHE.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                self._cache = {}
        self.disabled = os.getenv("LLM_DISABLED") == "1" or not self.key.startswith("sk-")

    def client(self):
        if self._client is None:
            from openai import OpenAI
            # Ask for gzip only: some installs have a brotli/zstd package that the HTTP client cannot use
            # ("Decompressor.decompress() got an unexpected keyword argument 'output_buffer_limit'").
            self._client = OpenAI(api_key=self.key, timeout=self.timeout, max_retries=0,
                                  default_headers={"Accept-Encoding": "gzip, deflate"})
        return self._client

    def cost(self, tin, tout):
        pi, po = PRICES.get(self.model, (0.15, 0.60))
        return (tin * pi + tout * po) / 1e6

    def _trace(self, rec):
        TRACE.parent.mkdir(parents=True, exist_ok=True)
        with _lock, open(TRACE, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def _save_cache(self):
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        with _lock:
            CACHE.write_text(json.dumps(self._cache, ensure_ascii=False), encoding="utf-8")

    def structured(self, purpose, prompt_name, user_content, schema, schema_name, validator, ref=None):
        """Returns (validated_object, meta). Raises LLMUnavailable after retries (caller falls back)."""
        system, version = prompt(prompt_name)
        key = hashlib.sha256(f"{version}|{self.model}|{user_content}".encode()).hexdigest()
        replay = os.getenv("LLM_REPLAY") == "1"          # replay cached real answers only (no network) - for re-scoring
        if self.disabled and not replay:
            raise LLMUnavailable("LLM disabled or no API key")   # true fallback: never served from cache
        if key in self._cache:
            obj = validator(self._cache[key])
            meta = dict(cache_hit=True, latency_ms=0, tokens_in=0, tokens_out=0, cost_usd=0.0, attempts=0)
            self._trace(dict(ts=time.time(), purpose=purpose, prompt=version, model=self.model, ref=ref, ok=True, **meta))
            return obj, meta
        if self.disabled or replay:
            raise LLMUnavailable("LLM disabled / replay mode and answer not cached")
        err = None
        for attempt in range(1, self.retries + 1):
            t0 = time.perf_counter()
            try:
                # temperature 0 for repeatable answers; some newer models reject it -> remembered and dropped
                no_temp = getattr(self, "_no_temperature", False) or self.model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
                extra = {} if no_temp else {"temperature": 0}
                r = self.client().chat.completions.create(
                    model=self.model, **extra,
                    messages=[{"role": "system", "content": system}, {"role": "user", "content": user_content}],
                    response_format={"type": "json_schema", "json_schema": {"name": schema_name, "strict": True, "schema": schema}})
                lat = (time.perf_counter() - t0) * 1000
                raw = json.loads(r.choices[0].message.content)
                obj = validator(raw)
                u = r.usage
                meta = dict(cache_hit=False, latency_ms=round(lat), tokens_in=u.prompt_tokens, tokens_out=u.completion_tokens,
                            cost_usd=round(self.cost(u.prompt_tokens, u.completion_tokens), 6), attempts=attempt)
                self._trace(dict(ts=time.time(), purpose=purpose, prompt=version, model=self.model, ref=ref, ok=True, **meta))
                self._cache[key] = raw
                self._save_cache()
                return obj, meta
            except Exception as e:  # noqa: BLE001 - network, rate limit, invalid JSON, schema violation
                err = f"{type(e).__name__}: {str(e)[:200]}"
                if "temperature" in str(e).lower() and not getattr(self, "_no_temperature", False):
                    self._no_temperature = True      # model does not support temperature: retry at once without it
                self._trace(dict(ts=time.time(), purpose=purpose, prompt=version, model=self.model, ref=ref, ok=False,
                                 attempts=attempt, error=err, latency_ms=round((time.perf_counter() - t0) * 1000)))
                time.sleep(min(4, 0.5 * 2 ** (attempt - 1)))
        raise LLMUnavailable(err)
