"""Find which OpenAI models this API key/project may use, and set the best one in .env.

    python -m planner.ai.check_models
Tries small, cheap models first (in order of preference), with one tiny call each (cost < US$0.0001)."""
import re
from pathlib import Path

from .llm import ROOT, load_env

PREFERENCE = ["gpt-6-luna", "gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1-nano", "gpt-5-mini", "gpt-5-nano", "gpt-4.1", "gpt-4o"]


def main():
    load_env()
    import os
    from openai import OpenAI
    c = OpenAI(api_key=os.getenv("OPENAI_API_KEY"), timeout=30, max_retries=0, default_headers={"Accept-Encoding": "gzip, deflate"})
    ok = []
    for m in PREFERENCE:
        try:
            r = c.chat.completions.create(model=m, messages=[{"role": "user", "content": "Reply with the word OK"}])
            print(f"  OK       {m:<14} -> {r.choices[0].message.content.strip()[:20]}")
            ok.append(m)
        except Exception as e:  # noqa: BLE001
            print(f"  no       {m:<14} -> {type(e).__name__}: {str(e)[:110]}")
    if not ok:
        print("\nNo model worked. Allow a model in platform.openai.com -> Settings -> Project -> Limits, or use another key.")
        return
    best = ok[0]
    env = ROOT / ".env"
    text = env.read_text(encoding="utf-8")
    text = re.sub(r"^OPENAI_MODEL=.*$", f"OPENAI_MODEL={best}", text, flags=re.M) if "OPENAI_MODEL=" in text else text + f"\nOPENAI_MODEL={best}\n"
    env.write_text(text, encoding="utf-8")
    print(f"\nUsing {best} (set OPENAI_MODEL={best} in .env). Models available: {', '.join(ok)}")


if __name__ == "__main__":
    main()
