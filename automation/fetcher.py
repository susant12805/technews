"""Fetch news from RSS feeds and normalize it into simple dicts."""

from __future__ import annotations

import hashlib
import html
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import feedparser
import requests

# (category, url, keyword_filter) — edit this list to change sources.
# keyword_filter=True is for general feeds that mix topics: only items matching
# KEYWORDS are kept. Feeds that are already about one category use False.
FEEDS = [
    # AI
    ("ai", "https://techcrunch.com/category/artificial-intelligence/feed/", False),
    ("ai", "https://www.technologyreview.com/topic/artificial-intelligence/feed", False),
    ("ai", "https://openai.com/news/rss.xml", False),
    # Tech
    ("tech", "https://www.theverge.com/rss/index.xml", True),
    ("tech", "https://feeds.arstechnica.com/arstechnica/index", True),
    ("tech", "https://hnrss.org/frontpage?points=200", True),  # only HN stories with 200+ points
    # Science
    ("science", "https://www.newscientist.com/feed/home/", False),
    ("science", "https://feeds.arstechnica.com/arstechnica/science", False),
    ("science", "https://www.nasa.gov/news-release/feed/", False),
    # Business
    ("business", "https://feeds.bbci.co.uk/news/business/rss.xml", False),
    ("business", "https://techcrunch.com/category/startups/feed/", False),
    # Gaming
    ("gaming", "https://www.polygon.com/rss/index.xml", False),
    ("gaming", "https://www.eurogamer.net/feed", False),
    ("gaming", "https://kotaku.com/rss", False),
    # Entertainment
    ("entertainment", "https://variety.com/feed/", False),
    ("entertainment", "https://deadline.com/feed/", False),
    ("entertainment", "https://www.hollywoodreporter.com/feed/", False),
    ("entertainment", "https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml", False),
    # Music
    ("music", "https://pitchfork.com/feed/feed-news/rss", False),
    ("music", "https://www.billboard.com/feed/", False),
    ("music", "https://www.rollingstone.com/music/music-news/feed/", False),
    ("music", "https://consequence.net/feed/", False),
    # Nepal (English-language Nepali outlets)
    ("nepal", "https://kathmandupost.com/rss", False),
    ("nepal", "https://english.onlinekhabar.com/feed", False),
    ("nepal", "https://www.nepalitimes.com/feed", False),
    ("nepal", "https://english.khabarhub.com/feed", False),
    ("nepal", "https://risingnepaldaily.com/rss", False),
]

# Clean display names for outlets whose feed title is messy (keyed by domain).
SOURCE_NAMES = {
    "kathmandupost.com": "The Kathmandu Post",       # feed calls itself "Kathamndu post RSS"
    "english.onlinekhabar.com": "OnlineKhabar English",
    "nepalitimes.com": "Nepali Times",
    "english.khabarhub.com": "Khabarhub",
    "risingnepaldaily.com": "The Rising Nepal",
}

# Skip links containing these parts (e.g. world news in a Nepal feed).
EXCLUDE_URL_PARTS = ["kathmandupost.com/world/"]

KEYWORDS = [
    "ai", "artificial intelligence", "machine learning", "llm", "gpt", "claude",
    "gemini", "openai", "anthropic", "robot", "neural", "deep learning", "chip",
    "semiconductor", "quantum", "startup", "software", "security", "data",
    "cloud", "apple", "google", "microsoft", "meta", "nvidia", "spacex",
]

# Whole-word match (optionally plural "s"), so "ai" does not match "said"/"email".
_KEYWORD_RE = re.compile(
    r"\b(?:" + "|".join(re.escape(k) for k in KEYWORDS) + r")s?\b",
    re.IGNORECASE,
)

# Hacker News feed descriptions are just link boilerplate — strip it.
_HN_JUNK_RE = re.compile(r"(Article URL|Comments URL|Points|# Comments):\s*[^<\s]*", re.IGNORECASE)

# Some sites block requests without a browser-like User-Agent.
USER_AGENT = "Mozilla/5.0 (compatible; TechNewsBot/1.0)"


def _domain(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def date_from_url(url: str, now: datetime) -> str | None:
    """For feeds without dates (Kathmandu Post): read /YYYY/MM/DD/ from the link.

    Only the day is known, so stories from today or yesterday (Nepal time) count
    as fresh; anything older keeps its real date and is filtered out as old.
    """
    match = re.search(r"/(20\d\d)/(\d{2})/(\d{2})/", url)
    if not match:
        return None
    try:
        day = datetime(int(match[1]), int(match[2]), int(match[3]), tzinfo=timezone.utc).date()
    except ValueError:
        return None
    nepal_today = (now + timedelta(hours=5, minutes=45)).date()
    if (nepal_today - day).days <= 1:
        return now.isoformat()
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).isoformat()


def make_id(url: str) -> str:
    """Stable id for an article: lowercase sha256 hex of its URL."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def to_iso(struct_time) -> str:
    """Convert feedparser's time.struct_time (UTC) to ISO 8601; fall back to now."""
    if struct_time:
        try:
            return datetime(*struct_time[:6], tzinfo=timezone.utc).isoformat()
        except (TypeError, ValueError):
            pass
    return datetime.now(timezone.utc).isoformat()


def relevant(title: str, summary: str) -> bool:
    """True if any keyword appears as a whole word in title + summary."""
    return bool(_KEYWORD_RE.search(f"{title} {summary}"))


def _https_or_none(url) -> str | None:
    """Keep only absolute https image URLs (http images would be blocked on an https site)."""
    url = (url or "").strip()
    return url if url.startswith("https://") else None


def feed_image(entry) -> str | None:
    """Best image URL inside an RSS entry: media tags, enclosures, then first <img>."""
    for media in (entry.get("media_content") or []) + (entry.get("media_thumbnail") or []):
        if media.get("medium", "image") == "image" or "image" in media.get("type", ""):
            url = _https_or_none(media.get("url"))
            if url:
                return url
    for link in entry.get("links") or []:
        if "image" in (link.get("type") or ""):
            url = _https_or_none(link.get("href"))
            if url:
                return url
    html_parts = [entry.get("summary") or ""]
    html_parts += [c.get("value", "") for c in entry.get("content") or []]
    match = re.search(r'<img[^>]+src=["\']([^"\']+)', " ".join(html_parts), re.IGNORECASE)
    return _https_or_none(match.group(1)) if match else None


_OG_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*>', re.IGNORECASE
)


def page_image(url: str) -> str | None:
    """Fallback: the article page's og:image / twitter:image. Never raises."""
    try:
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        tag = _OG_RE.search(response.text[:300_000])
        if tag:
            content = re.search(r'content=["\']([^"\']+)', tag.group(0), re.IGNORECASE)
            if content:
                return _https_or_none(html.unescape(content.group(1)))
    except Exception as exc:
        print(f"[fetcher] no page image for {url}: {exc.__class__.__name__}")
    return None


_DESC_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\'](?:og:description|twitter:description|description)["\'][^>]*>',
    re.IGNORECASE,
)


def page_description(url: str) -> str | None:
    """The article page's own short description (og:description etc.). Never raises."""
    try:
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=10)
        for tag in _DESC_RE.finditer(response.text[:300_000]):
            content = re.search(r'content=["\']([^"\']+)', tag.group(0), re.IGNORECASE)
            if content and content.group(1).strip():
                return html.unescape(content.group(1)).strip()
    except Exception as exc:
        print(f"[fetcher] no page description for {url}: {exc.__class__.__name__}")
    return None


def normalize(entry, category: str, source: str, keyword_filter: bool) -> dict | None:
    """Turn one feedparser entry into our article dict (None if unusable)."""
    url = (entry.get("link") or "").strip()
    title = html.unescape((entry.get("title") or "").strip())
    if not url or not title:
        return None
    if any(part in url for part in EXCLUDE_URL_PARTS):
        return None
    published = entry.get("published_parsed") or entry.get("updated_parsed")
    if published:
        published_iso = to_iso(published)
    else:  # no date in the feed: try the link, else assume it's new
        now = datetime.now(timezone.utc)
        published_iso = date_from_url(url, now) or now.isoformat()
    summary = _HN_JUNK_RE.sub("", entry.get("summary") or "")
    return {
        "id": make_id(url),
        "category": category,
        "title": title,
        "url": url,
        # Raw (may contain HTML); stripped later by the generator / escaped by the site.
        "summary": summary[:600],
        "source": SOURCE_NAMES.get(_domain(url), source),
        "published": published_iso,
        "image": feed_image(entry),  # may be None; main.py tries the page's og:image
        "keyword_filter": keyword_filter,
    }


def fetch_feed(feed: tuple, limit: int) -> list[dict]:
    """Fetch one feed. A broken feed is logged and returns [], never raises."""
    category, url, keyword_filter = feed
    try:
        parsed = feedparser.parse(url, agent=USER_AGENT)
        source = parsed.feed.get("title") or url
        entries = parsed.entries[:limit]
        if not entries:
            print(f"[fetcher] no entries from {url}")
        articles = [normalize(e, category, source, keyword_filter) for e in entries]
        return [a for a in articles if a]
    except Exception as exc:  # network/parse problems should not stop the run
        print(f"[fetcher] failed {url}: {exc}")
        return []


def fetch_candidates(limit_per_feed: int = 5) -> list[dict]:
    """Fetch all feeds in parallel (much faster than one by one)."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = pool.map(lambda feed: fetch_feed(feed, limit_per_feed), FEEDS)
    return [article for batch in results for article in batch]
