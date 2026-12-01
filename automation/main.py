"""Entry point (run every 15 min): fetch -> quality gate -> post every great new story.

Each run publishes every new story that passes the quality checks, up to a few
per run, so big news appears on the site within minutes instead of hourly.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fetcher import fetch_candidates, page_image, relevant
from generator import build_post

ROOT = Path(__file__).resolve().parent.parent  # repo root
SITE = ROOT / "site"
POSTS_DIR = SITE / "posts"
STATE_FILE = SITE / ".posted_state.json"
FEED_FILE = SITE / "feed.json"

# Site domain; the SITE_DOMAIN env var overrides it.
SITE_DOMAIN = os.environ.get("SITE_DOMAIN") or "https://tech.susantgyawali.com.np"

# ---- Tuning knobs ----
FEED_SIZE = 100                # posts kept in feed.json
MAX_AGE_HOURS = 12             # ignore stories older than this (keeps the site "breaking")
MAX_POSTS_PER_RUN = 6          # safety cap per run
MAX_PER_CATEGORY_PER_RUN = 2   # so one busy category can't take over a run
DAILY_CAP_PER_CATEGORY = 15    # hard ceiling per category per UTC day
DUPLICATE_SIMILARITY = 0.5     # title word overlap that counts as "same story"
STATE_KEEP = 5000              # how many seen ids / titles to remember

# Titles that are almost never "great news": shopping, puzzles, filler.
LOW_VALUE_RE = re.compile(
    r"\b(deals?|% off|sale|discount|coupon|promo code|black friday|cyber monday|prime day"
    r"|best .+ (to buy|for 20\d\d|of 20\d\d)|gift guide|how to watch|where to watch|live stream"
    r"|wordle|connections hints?|strands|crossword|horoscope|quiz|giveaway|sponsored"
    r"|codes|redeem|walkthrough|tier list|how to (get|unlock|beat|find|play)|tips and tricks"
    r"|everything we know|release date and time|what time does|ending explained|recap"
    r"|review roundup|podcast|newsletter|weekly roundup|this week in|apod)\b",
    re.IGNORECASE,
)
# "Watch: ..." / "... on 'Fallon': Watch" — video-clip posts, not news.
WATCH_CLIP_RE = re.compile(r"^\s*watch\b|\bwatch\s*$", re.IGNORECASE)


def write_json(path: Path, data) -> None:
    """Write JSON atomically (temp file + rename) so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_state() -> dict:
    """{"seen": [ids], "titles": [recent titles], "daily": {date: {category: count}}}."""
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        data = {}
    if isinstance(data, list):  # older format was a plain list of ids
        data = {"seen": data}
    return {"seen": data.get("seen", []), "titles": data.get("titles", []), "daily": data.get("daily", {})}


def title_words(title: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3}


def is_duplicate(title: str, recent_titles: list[str]) -> bool:
    """Same story from another outlet? Compare word overlap with recent titles."""
    words = title_words(title)
    if not words:
        return False
    for other in recent_titles:
        other_words = title_words(other)
        if other_words and len(words & other_words) / len(words | other_words) >= DUPLICATE_SIMILARITY:
            return True
    return False


def rejection_reason(article: dict, recent_titles: list[str], now: datetime) -> str | None:
    """Why this story is not great news (None = it passes)."""
    published = datetime.fromisoformat(article["published"])
    if now - published > timedelta(hours=MAX_AGE_HOURS):
        return "too old"
    if LOW_VALUE_RE.search(article["title"]) or WATCH_CLIP_RE.search(article["title"]):
        return "low-value"
    if article["keyword_filter"] and not relevant(article["title"], article["summary"]):
        return "off-topic"
    if is_duplicate(article["title"], recent_titles):
        return "duplicate"
    return None


def rebuild_feed() -> dict:
    """feed.json = newest FEED_SIZE posts from site/posts/, newest first."""
    posts = []
    for path in POSTS_DIR.glob("*.json"):
        try:
            posts.append(json.loads(path.read_text(encoding="utf-8")))
        except ValueError:
            print(f"[main] skipping unreadable {path.name}")
    posts.sort(key=lambda p: p["created_at"], reverse=True)
    posts = posts[:FEED_SIZE]
    feed = {"updated": posts[0]["created_at"] if posts else None, "posts": posts}
    write_json(FEED_FILE, feed)
    return feed


def main() -> int:
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    state = load_state()
    seen = set(state["seen"])
    daily = Counter(state["daily"].get(today, {}))  # only today's counts are kept

    candidates = [a for a in fetch_candidates() if a["id"] not in seen]
    candidates.sort(key=lambda a: a["published"], reverse=True)
    print(f"[main] {len(candidates)} new candidates")

    posted, this_run = [], Counter()
    skipped = Counter()

    def mark_seen(article):
        seen.add(article["id"])
        state["seen"].append(article["id"])

    for article in candidates:
        if len(posted) >= MAX_POSTS_PER_RUN:
            break
        reason = rejection_reason(article, state["titles"], now)
        if reason:
            skipped[reason] += 1
            mark_seen(article)  # never reconsider rejected stories
            continue
        cat = article["category"]
        if this_run[cat] >= MAX_PER_CATEGORY_PER_RUN or daily[cat] >= DAILY_CAP_PER_CATEGORY:
            skipped["capped (retry next run)"] += 1
            continue  # not marked seen: it can still go out next run while fresh

        if not article.get("image"):
            article["image"] = page_image(article["url"])
        post = build_post(article, SITE_DOMAIN)
        mark_seen(article)
        if post is None:
            skipped["LLM: not newsworthy"] += 1
            continue

        write_json(POSTS_DIR / f"{post['id']}.json", post)
        state["titles"].append(article["title"])
        posted.append(post)
        this_run[cat] += 1
        daily[cat] += 1
        print(f"[main] posted [{cat}] {post['headline']}")

    state["seen"] = state["seen"][-STATE_KEEP:]
    state["titles"] = state["titles"][-300:]
    state["daily"] = {today: dict(daily)}
    write_json(STATE_FILE, state)

    if skipped:
        print("[main] skipped: " + ", ".join(f"{n} {why}" for why, n in skipped.items()))
    if not posted:
        print("[main] no great new stories this run")
        return 0
    feed = rebuild_feed()
    print(f"[main] posted {len(posted)} stories; feed.json has {len(feed['posts'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
