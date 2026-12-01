"""Turn a fetched article into a post: LLM rewrite if configured, else a template.

The LLM only ever sees the fetched title/summary, and any failure falls back
to the template — this module never raises out of build_post().
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timezone

import requests

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"

# Stories the LLM rates below this (1-10) are skipped. Only applies when a key is set.
MIN_SCORE = int(os.environ.get("LLM_MIN_SCORE") or 6)

SYSTEM_PROMPT = (
    "You rewrite news items for a news site. Use ONLY the facts in the provided "
    "article data. Never add facts, numbers, names, quotes, or context that are "
    "not in the data. No speculation, no opinions, no emojis. If the data is "
    "thin, write a shorter summary rather than inventing details. "
    "Also rate how newsworthy the story is for a general audience interested in "
    "tech, science, business, gaming, entertainment and music: "
    "9-10 = major, widely important news; 7-8 = significant; 4-6 = routine; "
    "1-3 = minor, promotional, listicle, opinion or filler. "
    'Respond with JSON only: {"headline": "...", "summary": "...", "score": <1-10>}. '
    "headline: factual, at most 12 words. summary: 2-3 sentences."
)


def strip_html(text: str) -> str:
    """Remove tags, decode entities, collapse whitespace."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def truncate(text: str, limit: int) -> str:
    """Cut text to `limit` chars at a word boundary, adding an ellipsis if it was cut."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    if " " in cut[limit // 2 :]:  # don't chop mid-word unless the text has no spaces
        cut = cut[: cut.rfind(" ")]
    return cut.rstrip(" ,;:-") + "…"


def extract_json(text: str) -> dict:
    """Parse the first {...} block in an LLM reply (models sometimes add prose)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in LLM response")
    return json.loads(text[start : end + 1])


def template_content(article: dict) -> tuple[str, str]:
    """Headline + summary built purely from the source data."""
    headline = truncate(article["title"], 140)
    summary = truncate(strip_html(article["summary"]), 280)
    # Hacker News items often only contain a "Comments" link — don't post that.
    if len(summary) < 20:
        summary = f"Read the full story at {article['source']}."
    return headline, summary


def llm_content(article: dict, api_key: str) -> tuple[str, str, int]:
    """Ask an OpenAI-compatible API to rewrite and score the article. Raises on any problem."""
    base_url = (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODEL
    article_data = (
        f"Category: {article['category']}\n"
        f"Title: {article['title']}\n"
        f"Source: {article['source']}\n"
        f"Text: {strip_html(article['summary']) or '(no text, title only)'}"
    )
    response = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": article_data},
            ],
        },
        timeout=60,
    )
    response.raise_for_status()
    reply = response.json()["choices"][0]["message"]["content"]
    data = extract_json(reply)
    headline = str(data.get("headline", "")).strip()
    summary = str(data.get("summary", "")).strip()
    if not headline or not summary:
        raise ValueError("LLM JSON missing headline or summary")
    try:
        score = int(data.get("score", 10))
    except (TypeError, ValueError):
        score = 10  # unreadable score: don't drop the story over it
    return truncate(headline, 140), truncate(summary, 600), score


def build_post(article: dict, domain: str) -> dict | None:
    """Build the final post dict.

    Returns None only when the LLM rated the story below MIN_SCORE. Any LLM
    error falls back to the template, so a post is otherwise always produced.
    """
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    headline = summary = None
    if api_key:
        try:
            headline, summary, score = llm_content(article, api_key)
            if score < MIN_SCORE:
                print(f"[generator] LLM score {score} < {MIN_SCORE}, skipping: {article['title']}")
                return None
            print(f"[generator] used LLM rewrite (score {score})")
        except Exception as exc:
            print(f"[generator] LLM failed ({exc.__class__.__name__}: {exc}); using template")
    if headline is None:
        headline, summary = template_content(article)
        if not api_key:
            print("[generator] no LLM_API_KEY; using template")

    return {
        "id": article["id"],
        "created_at": datetime.now(timezone.utc).isoformat(),
        "category": article["category"],
        "headline": headline,
        "summary": summary,
        "source_name": article["source"],
        "source_url": article["url"],
        "image": article.get("image"),  # publisher's image URL, or None
        "post_url": f"{domain.rstrip('/')}/?slug={article['id']}",
    }
