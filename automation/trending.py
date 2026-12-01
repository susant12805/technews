"""Popularity signals: decide whether a story is actually trending.

RSS feeds have no view counts, so popularity is estimated from free signals:
  - Google News Top Stories (Google ranks these by coverage and attention)
  - How many of our own feeds cover the same story
  - Hacker News front page with 200+ points (that feed is already filtered)
  - Google Trends: terms people are searching for right now
"""

from __future__ import annotations

import math
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import feedparser

from fetcher import USER_AGENT

_GN = "https://news.google.com/rss/headlines/section/topic/{}?hl=en-US&gl=US&ceid=US:en"
GOOGLE_NEWS_TOPICS = ["TECHNOLOGY", "SCIENCE", "BUSINESS", "ENTERTAINMENT"]
GOOGLE_TRENDS_FEEDS = ["https://trends.google.com/trending/rss?geo=US"]
# Extra coverage evidence: everything Google News indexed about Nepal in the last day.
# Each result names its publisher, so it shows how many outlets are running a story.
COVERAGE_SEARCHES = ["https://news.google.com/rss/search?q=Nepal+when:1d&hl=en-NP&gl=NP&ceid=NP:en"]

# Points per signal, and the score a story needs to count as trending.
POINTS_GOOGLE_TOP_STORY = 3
POINTS_PER_EXTRA_OUTLET = 2
MAX_OUTLET_POINTS = 4
POINTS_HACKER_NEWS = 3
POINTS_SEARCH_TREND = 2
TRENDING_THRESHOLD = 3

# Common words that say nothing about which story a headline is about.
_STOPWORDS = set("""
about after again against also amid back been before being best between could does down
from have here into just like make more most much news next only over says said should
than that their them then there these they this those through under until very what when
where which while will with would year years your first last week today report reports
""".split())


def keywords(title: str) -> set[str]:
    """Meaningful lowercase words in a headline."""
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if len(w) > 3 and w not in _STOPWORDS}


# Word rarity weights (set by learn_word_weights). Rare words like names
# ("Caine", "Snail") identify a story; common ones ("tour", "2027") don't.
_WEIGHTS: dict[str, float] = {}
_DEFAULT_WEIGHT = 1.0


def learn_word_weights(titles: list[str]) -> None:
    """Weight each word by how rare it is across all headlines seen this run (IDF)."""
    global _DEFAULT_WEIGHT
    docs = [keywords(t) for t in titles]
    df = Counter(w for words in docs for w in words)
    n = max(1, len(docs))
    _WEIGHTS.clear()
    _WEIGHTS.update({w: math.log(n / c) for w, c in df.items()})
    _DEFAULT_WEIGHT = math.log(n)  # unseen word = as rare as it gets


def _weight(words: set[str]) -> float:
    return sum(_WEIGHTS.get(w, _DEFAULT_WEIGHT) for w in words)


def same_story(a: set[str], b: set[str]) -> bool:
    """Do two headlines (as keyword sets) describe the same story?

    Outlets word headlines differently, so instead of exact matches this checks
    that the shared words carry most of the shorter headline's *weight*: sharing
    a rare name counts far more than sharing common words like "tour" or "2027".
    """
    shared = a & b
    if len(shared) < 2 or not a or not b:
        return False
    return _weight(shared) / min(_weight(a), _weight(b)) >= 0.6


def _strip_publisher(title: str) -> str:
    """Google News titles end with ' - Publisher'."""
    return title.rsplit(" - ", 1)[0] if " - " in title else title


def _fetch(url: str) -> list:
    try:
        return feedparser.parse(url, agent=USER_AGENT).entries
    except Exception as exc:
        print(f"[trending] failed {url}: {exc}")
        return []


def domain(url: str) -> str:
    """Outlet identity for coverage counting: 'kathmandupost.com', 'variety.com', ..."""
    host = urlparse(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host


def fetch_signals() -> dict:
    """Download Google News top stories, coverage searches and Google Trends. Never raises."""
    groups = [[_GN.format(t) for t in GOOGLE_NEWS_TOPICS], GOOGLE_TRENDS_FEEDS, COVERAGE_SEARCHES]
    urls = [u for group in groups for u in group]
    with ThreadPoolExecutor(max_workers=len(urls)) as pool:
        results = iter(list(pool.map(_fetch, urls)))
    gn_entries, trend_entries, search_entries = (
        [e for _ in group for e in next(results)] for group in groups
    )
    signals = {
        "top_story_titles": [_strip_publisher(e.get("title", "")) for e in gn_entries],
        "top_stories": [keywords(_strip_publisher(e.get("title", ""))) for e in gn_entries],
        # Only multi-word or long terms, so "guyana" style one-word trends don't over-match.
        "search_terms": [
            t for t in (e.get("title", "").strip().lower() for e in trend_entries)
            if len(t) >= 6
        ],
        # (publisher domain, headline keywords) from coverage searches
        "coverage_pool": [
            (domain((e.get("source") or {}).get("href", "")), keywords(_strip_publisher(e.get("title", ""))))
            for e in search_entries
        ],
        "coverage_titles": [_strip_publisher(e.get("title", "")) for e in search_entries],
    }
    print(f"[trending] {len(signals['top_stories'])} Google top stories, "
          f"{len(signals['search_terms'])} search trends, "
          f"{len(signals['coverage_pool'])} coverage-search results")
    return signals


def keyed(articles: list[dict]) -> list[tuple[str, set[str]]]:
    """(outlet domain, headline keywords) for each article — computed once, reused for matching."""
    return [(domain(a["url"]), keywords(a["title"])) for a in articles]


def count_outlets(title: str, keyed_articles: list[tuple[str, set[str]]]) -> int:
    """How many different outlets are running this story right now."""
    words = keywords(title)
    return max(1, len({outlet for outlet, other in keyed_articles if outlet and same_story(words, other)}))


def coverage_counts(articles: list[dict], extra: list[tuple[str, set[str]]] = ()) -> dict[str, int]:
    """For each article id: how many different outlets (our feeds + coverage searches) ran it."""
    pool = keyed(articles) + list(extra)
    return {a["id"]: count_outlets(a["title"], pool) for a in articles}


def trend_score(article: dict, signals: dict, outlets: int) -> tuple[int, list[str]]:
    """Popularity score for one article, plus the reasons (for logs)."""
    words = keywords(article["title"])
    score, reasons = 0, []
    if any(same_story(words, top) for top in signals["top_stories"] if top):
        score += POINTS_GOOGLE_TOP_STORY
        reasons.append("google-top-story")
    if outlets > 1:
        score += min(MAX_OUTLET_POINTS, POINTS_PER_EXTRA_OUTLET * (outlets - 1))
        reasons.append(f"{outlets}-outlets")
    if "hnrss.org" in article["url"] or "Hacker News" in article["source"]:
        score += POINTS_HACKER_NEWS
        reasons.append("hn-200+")
    title = article["title"].lower()
    if any(term in title for term in signals["search_terms"]):
        score += POINTS_SEARCH_TREND
        reasons.append("search-trend")
    return score, reasons
