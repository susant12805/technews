"""Decide when to deploy the site to Vercel, so we stay under its daily deployment limit.

The automation commits every few minutes, but Vercel's Hobby plan allows about
100 deployments a day. So the workflow deploys (with the Vercel CLI) only when:
  - the site's files changed since the last deployment, AND
  - at least MIN_GAP_MINUTES passed since it (BREAKING_GAP_MINUTES if a new
    breaking story arrived).

    python automation/deploy_gate.py check   -> exit 0 = deploy now, exit 1 = not yet
    python automation/deploy_gate.py mark    -> record a successful deployment
    python automation/deploy_gate.py failed  -> record a failed one (wait before retrying)

The last deployment is remembered in deploy_state.json at the repo root.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
STATE_FILE = ROOT / "deploy_state.json"

MIN_GAP_MINUTES = 20        # normal pace: at most ~72 deployments a day
BREAKING_GAP_MINUTES = 5    # a breaking story may go out sooner
BREAKING_SCORE = 6          # same meaning as BREAKING_SCORE in main.py
FAIL_BACKOFF_MINUTES = 60   # after a failed deployment (e.g. Vercel's limit), wait this long

# Files that change on every run but don't affect what visitors see.
IGNORED = {".posted_state.json"}


def site_hash() -> str:
    """Fingerprint of everything that gets published (paths + contents)."""
    digest = hashlib.sha256()
    for path in sorted(p for p in SITE.rglob("*") if p.is_file() and p.name not in IGNORED):
        digest.update(str(path.relative_to(SITE)).encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def has_new_breaking_story(since: datetime) -> bool:
    try:
        posts = json.loads((SITE / "feed.json").read_text(encoding="utf-8"))["posts"]
    except (FileNotFoundError, ValueError, KeyError):
        return False
    return any(
        (p.get("trend") or 0) >= BREAKING_SCORE and datetime.fromisoformat(p["created_at"]) > since
        for p in posts
    )


def should_deploy(now: datetime) -> tuple[bool, str]:
    state = load_state()
    if "failed_at" in state:
        since_fail = now - datetime.fromisoformat(state["failed_at"])
        if since_fail < timedelta(minutes=FAIL_BACKOFF_MINUTES):
            return False, f"last deployment failed {int(since_fail.total_seconds() // 60)} min ago; backing off"
    if state.get("site_hash") == site_hash():
        return False, "site unchanged since last deployment"
    if "deployed_at" not in state:
        return True, "no deployment recorded yet"
    last = datetime.fromisoformat(state["deployed_at"])
    waited = now - last
    if waited >= timedelta(minutes=MIN_GAP_MINUTES):
        return True, f"{int(waited.total_seconds() // 60)} min since last deployment"
    if waited >= timedelta(minutes=BREAKING_GAP_MINUTES) and has_new_breaking_story(last):
        return True, "breaking story"
    return False, f"last deployment only {int(waited.total_seconds() // 60)} min ago"


def main() -> int:
    now = datetime.now(timezone.utc)
    command = sys.argv[1] if len(sys.argv) > 1 else "check"
    if command == "mark":
        STATE_FILE.write_text(json.dumps({"deployed_at": now.isoformat(), "site_hash": site_hash()}, indent=2) + "\n")
        print("[deploy] recorded deployment")
        return 0
    if command == "failed":
        state = load_state()
        state["failed_at"] = now.isoformat()
        STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")
        print(f"[deploy] recorded failed deployment; next try in {FAIL_BACKOFF_MINUTES} min")
        return 0
    deploy, reason = should_deploy(now)
    print(f"[deploy] {'DEPLOY' if deploy else 'skip'}: {reason}")
    return 0 if deploy else 1


if __name__ == "__main__":
    sys.exit(main())
