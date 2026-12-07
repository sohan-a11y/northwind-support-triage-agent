#!/usr/bin/env bash
# One-time setup for macOS / Linux. Safe to re-run.
#   bash setup.sh
# Creates .venv, installs dependencies, creates .env from .env.example and asks for
# the API key (input hidden). The key is written only to .env, which git ignores.
set -euo pipefail
cd "$(dirname "$0")"

PY=""
for c in python3.13 python3.12 python3.11 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then echo "Python 3.11 or newer is required." >&2; exit 1; fi
echo "Using $($PY --version)"

[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install -r requirements-dev.txt

[ -f .env ] || cp .env.example .env

# A key exported in the shell overrides .env: warn about it.
if [ -n "${LLM_API_KEY:-}" ]; then
  echo "WARNING: LLM_API_KEY is set in your shell. It overrides .env. Run: unset LLM_API_KEY"
fi

current="$(.venv/bin/python -c 'import re,pathlib;m=re.search(r"^LLM_API_KEY=(.*)$",pathlib.Path(".env").read_text(),re.M);print((m.group(1) if m else "").strip())')"
if [ -z "$current" ]; then
  read -r -s -p "Paste your LLM API key (input hidden, press Enter to skip): " key; echo
  if [ -n "$key" ]; then
    KEY="$key" .venv/bin/python - <<'PY'
import os, pathlib, re
p = pathlib.Path(".env")
t = p.read_text()
k = os.environ["KEY"].strip()
t = re.sub(r"^LLM_API_KEY=.*$", lambda m: "LLM_API_KEY=" + k, t, count=1, flags=re.M)
p.write_text(t)
PY
    echo "Saved to .env"
  fi
fi

.venv/bin/python - <<'PY'
import hashlib
from triage.config import Settings
s = Settings()
fp = hashlib.sha256(s.api_key.encode()).hexdigest()[:8] if s.api_key else "-"
print(f"key length: {len(s.api_key)}  fingerprint: {fp}  model: {s.primary_model}  base url: {s.base_url}")
PY

echo
echo "Next:"
echo "  source .venv/bin/activate"
echo "  pytest -q"
echo "  python run.py --input data/tickets.json --samples 1 --no-cache"
