"""Run before every git push:  python check_secrets.py
Fails if any file that git would upload contains something that looks like an API key."""
import re
import subprocess
import sys
from pathlib import Path

PAT = re.compile(r"sk-(proj-)?[A-Za-z0-9_\-]{20,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}")
try:
    files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], capture_output=True, text=True,
                           check=True).stdout.split()
except Exception:  # noqa: BLE001 - not a git repo yet: scan everything except .env
    files = [str(p) for p in Path(".").rglob("*") if p.is_file() and ".git" not in p.parts and p.name != ".env"]
bad = []
for f in files:
    if f == ".env" or f.endswith(".env"):
        bad.append(f"{f}: .env file would be uploaded!")
        continue
    try:
        if PAT.search(Path(f).read_text(encoding="utf-8", errors="ignore")):
            bad.append(f)
    except OSError:
        pass
if bad:
    print("STOP - possible secrets in:\n  " + "\n  ".join(bad))
    sys.exit(1)
print(f"OK - {len(files)} files checked, no API keys found, .env not included.")
