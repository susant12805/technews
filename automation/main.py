"""Entry point (run every few minutes): fetch -> quality gate -> post -> mark hot stories.

Every story that passes the quality checks is published. Each post also gets a
trending score (see trending.py); posts scoring TRENDING_THRESHOLD or more are
flagged "hot" and shown in the site's Hot section. Recent posts are re-scored
on every run, so a story that catches on after it was published becomes hot too.

Run with --dry-run to see every candidate's verdict and score without posting.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import trending
from fetcher import fetch_candidates, page_description, page_image, relevant
import generator
from generator import build_post

ROOT = Path(__file__).resolve().parent.parent  # repo root
SITE = ROOT / "site"
POSTS_DIR = SITE / "posts"
STATE_FILE = SITE / ".posted_state.json"
FEED_FILE = SITE / "feed.json"

# Site domain; the SITE_DOMAIN env var overrides it.
SITE_DOMAIN = os.environ.get("SITE_DOMAIN") or "https://tech.susantgyawali.com.np"

# ---- Tuning knobs ----
FEED_SIZE = 150                # posts kept in feed.json (8 categories share it)
MAX_AGE_HOURS = 12             # ignore stories older than this (keeps the site "breaking")
MAX_POSTS_PER_RUN = 6          # safety cap per run
MAX_PER_CATEGORY_PER_RUN = 2   # so one busy category can't take over a run
DAILY_CAP_PER_CATEGORY = 20    # ceiling per category per UTC day (spread over the day, see paced())
BREAKING_SCORE = 6             # stories this popular skip the daily cap (still max 6 per run)
HOT_WINDOW_HOURS = 24          # posts this recent are re-scored and can still become hot
# LLM (Gemini free tier) call budget. Each new post = 1 call (rewrite + score + Nepali).
LLM_CALLS_PER_RUN = 8          # stays under the free tier's requests-per-minute limit
LLM_DAILY_BUDGET = int(os.environ.get("LLM_DAILY_BUDGET") or 200)  # per UTC day
TRANSLATE_PER_RUN = 4          # older posts translated per run (uses leftover budget)
TRANSLATE_WINDOW_HOURS = 72    # only posts this recent get translated afterwards
ITEMS_PER_FEED = 15            # recent items read per feed (more = better coverage detection)
STATE_KEEP = 5000              # how many seen ids / titles to remember
# Trending threshold and signal points live in trending.py.

# Titles that are almost never "great news": shopping, puzzles, filler.
LOW_VALUE_RE = re.compile(
    r"\b(deals?|% off|sale|discount|coupon|promo code|black friday|cyber monday|prime day"
    r"|best .+ (to buy|for 20\d\d|of 20\d\d)|gift guide|how to watch|where to watch|live stream"
    r"|wordle|connections hints?|strands|crossword|horoscope|quiz|giveaway|sponsored"
    r"|codes|redeem|walkthrough|tier list|how to (get|unlock|beat|find|play)|tips and tricks"
    r"|everything we know|release date and time|what time does|ending explained|recap"
    r"|review roundup|podcast|newsletter|weekly roundup|this week in|apod|in a nutshell|news in brief)\b",
    re.IGNORECASE,
)
# "Watch: ..." / "... on 'Fallon': Watch" — video-clip posts, not news.
WATCH_CLIP_RE = re.compile(r"^\s*watch\b|\bwatch\s*$", re.IGNORECASE)


def paced(daily_limit: int, now: datetime) -> int:
    """How much of a daily limit may be used by now (UTC), so it lasts all day.

    With runs every few minutes, a plain daily cap is used up by morning and the
    rest of the day goes quiet. This allows the day's share up to the current
    hour, plus one hour of headroom for bursts of news.
    """
    elapsed_minutes = now.hour * 60 + now.minute
    return math.ceil(daily_limit * min(1.0, (elapsed_minutes + 60) / 1440))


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
    return {
        "seen": data.get("seen", []),
        "titles": data.get("titles", []),
        "daily": data.get("daily", {}),
        "llm": data.get("llm", {}),  # {"date": "YYYY-MM-DD", "calls": n}
    }


def is_duplicate(title: str, recent_titles: list[str]) -> bool:
    """Did we already post this story (possibly from another outlet)?"""
    words = trending.keywords(title)
    return bool(words) and any(trending.same_story(words, trending.keywords(t)) for t in recent_titles)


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


def refresh_hot(fetched: list[dict], signals: dict, now: datetime) -> int:
    """Re-score recent posts; flag the ones that have started trending. Returns how many changed."""
    keyed = trending.keyed(fetched) + signals["coverage_pool"]
    changed = 0
    for path in POSTS_DIR.glob("*.json"):
        try:
            post = json.loads(path.read_text(encoding="utf-8"))
            created = datetime.fromisoformat(post["created_at"])
        except (ValueError, KeyError):
            continue
        if post.get("hot") or now - created > timedelta(hours=HOT_WINDOW_HOURS):
            continue
        title = post.get("source_title") or post["headline"]
        as_article = {"title": title, "url": post["source_url"], "source": post["source_name"]}
        score, reasons = trending.trend_score(as_article, signals, trending.count_outlets(title, keyed))
        if score >= trending.TRENDING_THRESHOLD:
            post.update(trend=score, hot=True, hot_since=now.isoformat())
            write_json(path, post)
            changed += 1
            print(f"[main] now hot (trend {score}: {', '.join(reasons)}): {post['headline']}")
    return changed


def repair_english(limit: int | None = 10) -> int:
    """Fix posts whose English headline/summary came back in Nepali from the LLM.

    The English summary is rebuilt from the article page's own description (so it
    is still the source's text); the Nepali translation is kept. Returns how many.
    """
    fixed = 0
    for path in POSTS_DIR.glob("*.json"):
        try:
            post = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if not (generator.is_nepali(post.get("headline")) or generator.is_nepali(post.get("summary"))):
            continue
        if limit is not None and fixed >= limit:
            break  # each repair fetches a page; keep runs short (the rest are fixed next run)
        if generator.is_nepali(post.get("headline")):
            post["headline"] = generator.truncate(post.get("source_title") or post["source_name"], 140)
        if generator.is_nepali(post.get("summary")):
            desc = generator.strip_html(page_description(post["source_url"]) or "")
            if len(desc) >= 40 and not generator.is_nepali(desc):
                post["summary"] = generator.truncate(desc, 280)
            else:
                post["summary"] = f"Read the full story at {generator.clean_source(post['source_name'])}."
        write_json(path, post)
        fixed += 1
        print(f"[main] repaired English text: {post['headline'][:70]}")
    return fixed


def translate_missing(now: datetime) -> int:
    """Add Nepali to recent posts that don't have it yet (newest first). Returns how many."""
    posts = []
    for path in POSTS_DIR.glob("*.json"):
        try:
            post = json.loads(path.read_text(encoding="utf-8"))
            created = datetime.fromisoformat(post["created_at"])
        except (ValueError, KeyError):
            continue
        if not post.get("headline_ne") and now - created <= timedelta(hours=TRANSLATE_WINDOW_HOURS):
            posts.append((post["created_at"], path, post))
    done = 0
    for _, path, post in sorted(posts, key=lambda x: x[0], reverse=True)[:TRANSLATE_PER_RUN]:
        if not generator.llm_available():
            break
        nepali = generator.translate(post["headline"], post["summary"])
        if nepali:
            post["headline_ne"], post["summary_ne"] = nepali
            write_json(path, post)
            done += 1
    if done:
        print(f"[main] translated {done} older posts to Nepali")
    return done


def main(dry_run: bool = False) -> int:
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    state = load_state()
    seen = set(state["seen"])
    daily = Counter(state["daily"].get(today, {}))  # only today's counts are kept

    # How many LLM calls this run may use: per-run cap, and what's left of today's budget.
    llm_today = state["llm"].get("calls", 0) if state["llm"].get("date") == today else 0
    generator.set_budget(max(0, min(LLM_CALLS_PER_RUN, paced(LLM_DAILY_BUDGET, now) - llm_today)))

    fetched = fetch_candidates(ITEMS_PER_FEED)
    signals = trending.fetch_signals()
    trending.learn_word_weights(
        [a["title"] for a in fetched] + signals["top_story_titles"] + signals["coverage_titles"]
    )
    # Coverage counts use every fetched story (including ones already posted) plus coverage searches.
    outlets = trending.coverage_counts(fetched, signals["coverage_pool"])

    candidates = []
    for article in fetched:
        if article["id"] in seen:
            continue
        article["trend"], article["trend_reasons"] = trending.trend_score(article, signals, outlets[article["id"]])
        candidates.append(article)
    # Hot stories first (so caps never hold them back), then ones with a picture, then newest.
    candidates.sort(key=lambda a: (a["trend"], bool(a.get("image")), a["published"]), reverse=True)
    print(f"[main] {len(candidates)} new candidates")

    if dry_run:
        return print_dry_run(candidates, state, now)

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
        over_daily = daily[cat] >= paced(DAILY_CAP_PER_CATEGORY, now) and article["trend"] < BREAKING_SCORE
        if this_run[cat] >= MAX_PER_CATEGORY_PER_RUN or over_daily:
            skipped["capped (retry next run)"] += 1
            continue  # not marked seen: it can still go out next run while fresh

        if not article.get("image"):
            article["image"] = page_image(article["url"])
        post = build_post(article, SITE_DOMAIN)
        mark_seen(article)
        if post is None:
            skipped["LLM: not newsworthy"] += 1
            continue

        hot = article["trend"] >= trending.TRENDING_THRESHOLD
        post.update(source_title=article["title"], trend=article["trend"], hot=hot)
        if hot:
            post["hot_since"] = post["created_at"]
        write_json(POSTS_DIR / f"{post['id']}.json", post)
        state["titles"].append(article["title"])
        posted.append(post)
        this_run[cat] += 1
        daily[cat] += 1
        label = f"HOT {article['trend']}" if hot else f"trend {article['trend']}"
        print(f"[main] posted [{cat}] ({label}) {post['headline']}")

    newly_hot = refresh_hot(fetched, signals, now)
    translated = translate_missing(now)
    repaired = repair_english()
    state["llm"] = {"date": today, "calls": llm_today + generator.calls_used()}
    if generator.calls_used():
        print(f"[main] LLM calls: {generator.calls_used()} this run, {state['llm']['calls']}/{LLM_DAILY_BUDGET} today")

    state["seen"] = state["seen"][-STATE_KEEP:]
    state["titles"] = state["titles"][-300:]
    state["daily"] = {today: dict(daily)}
    write_json(STATE_FILE, state)

    if skipped:
        print("[main] skipped: " + ", ".join(f"{n} {why}" for why, n in skipped.items()))
    if not posted and not newly_hot and not translated and not repaired:
        print("[main] nothing new this run")
        return 0
    feed = rebuild_feed()
    hot_count = sum(1 for p in feed["posts"] if p.get("hot"))
    print(f"[main] posted {len(posted)}, {newly_hot} became hot, {translated} translated; feed.json has {len(feed['posts'])} ({hot_count} hot)")
    return 0


def print_dry_run(candidates: list[dict], state: dict, now: datetime) -> int:
    """Show what would happen to each candidate, without writing anything."""
    counts = Counter()
    titles = list(state["titles"])  # copy: simulate posting so same-story repeats show as duplicates
    for a in candidates:
        reason = rejection_reason(a, titles, now)
        if reason:
            verdict = f"skip: {reason}"
        else:
            verdict = "POST (HOT)" if a["trend"] >= trending.TRENDING_THRESHOLD else "POST"
            titles.append(a["title"])
        counts[verdict.split(":")[0]] += 1
        if not reason:
            why = ", ".join(a["trend_reasons"]) or "-"
            print(f"  {verdict:11} trend {a['trend']:>2} [{a['category']}] {a['title'][:72]}  ({why})")
    print(f"[dry-run] {dict(counts)} (before per-run and daily caps)")
    return 0


if __name__ == "__main__":
    sys.exit(main(dry_run="--dry-run" in sys.argv))
