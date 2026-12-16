"""Turn a fetched article into a post: LLM rewrite (+ Nepali translation) if configured, else a template.

The LLM only ever sees the fetched title/summary, and any failure falls back
to the template — this module never raises out of build_post().

Works with any OpenAI-compatible chat API. The workflow is set up for Google
Gemini's free tier (LLM_BASE_URL = https://generativelanguage.googleapis.com/v1beta/openai).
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

_NEPALI_RULES = (
    "Nepali fields: translate YOUR English headline and summary into natural, fluent "
    "Nepali in Devanagari script, as a Nepali news site would write it. Translate "
    "faithfully: same facts, nothing added or removed. Keep names of people, companies, "
    "products and publications recognisable (transliterate them or keep the original "
    "spelling when that is how Nepali media writes them). Digits may stay as written."
)

SYSTEM_PROMPT = (
    "You rewrite news items for a news site. Use ONLY the facts in the provided "
    "article data. Never add facts, numbers, names, quotes, or context that are "
    "not in the data. No speculation, no opinions, no emojis. If the data is "
    "thin, write a shorter summary rather than inventing details. "
    "Also rate how newsworthy the story is for a general audience interested in "
    "tech, science, business, gaming, entertainment, music and Nepal: "
    "9-10 = major, widely important news; 7-8 = significant; 4-6 = routine; "
    "1-3 = minor, promotional, listicle, opinion or filler. "
    + _NEPALI_RULES + " "
    'Respond with JSON only: {"headline": "...", "summary": "...", "score": <1-10>, '
    '"headline_ne": "...", "summary_ne": "..."}. '
    "headline: factual, at most 12 words. summary: 2-3 sentences. "
    "IMPORTANT: headline and summary MUST be in English; only headline_ne and "
    "summary_ne are in Nepali."
)

TRANSLATE_PROMPT = (
    "You translate news for a Nepali-language edition of a news site. "
    + _NEPALI_RULES + " "
    'Respond with JSON only: {"headline_ne": "...", "summary_ne": "..."}.'
)

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


# ---- Call budget -------------------------------------------------------------
# Gemini's free tier limits requests per minute and per day. main.py sets how many
# calls this run may make; once it's used up (or the API says 429 "too many
# requests"), everything falls back to the template for the rest of the run.

class BudgetExhausted(Exception):
    pass


_budget = {"left": None, "used": 0, "blocked": False}  # left=None means unlimited


def set_budget(calls: int | None) -> None:
    _budget.update(left=calls, used=0, blocked=False)


def calls_used() -> int:
    return _budget["used"]


def llm_available() -> bool:
    """Is a key set and is there budget left for another call this run?"""
    if not os.environ.get("LLM_API_KEY", "").strip() or _budget["blocked"]:
        return False
    return _budget["left"] is None or _budget["left"] > 0


def _chat(system: str, user: str) -> dict:
    """One chat-completion call that must return a JSON object. Raises on any problem."""
    if not llm_available():
        raise BudgetExhausted("LLM call budget used up for this run")
    base_url = (os.environ.get("LLM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODEL
    _budget["used"] += 1
    if _budget["left"] is not None:
        _budget["left"] -= 1
    response = requests.post(
        f"{base_url}/chat/completions",
        headers={"Authorization": f"Bearer {os.environ['LLM_API_KEY'].strip()}"},
        json={
            "model": model,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        },
        timeout=60,
    )
    if response.status_code == 429:  # rate limit / daily quota: stop calling this run
        _budget["blocked"] = True
    response.raise_for_status()
    return extract_json(response.json()["choices"][0]["message"]["content"])


# ---- Text helpers -------------------------------------------------------------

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
    """Parse the first {...} block in an LLM reply (models sometimes add prose or ``` fences)."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in LLM response")
    return json.loads(text[start : end + 1])


def clean_source(name: str) -> str:
    """'Hacker News: Front Page' -> 'Hacker News' (for text shown to readers)."""
    return re.sub(r":\s.*$", "", name or "").strip() or name


def is_nepali(text: str) -> bool:
    """Does the text contain Devanagari (Nepali) script?"""
    return bool(_DEVANAGARI.search(text or ""))


def _nepali(data: dict) -> tuple[str, str] | None:
    """Validated (headline_ne, summary_ne) from an LLM reply, or None."""
    head = str(data.get("headline_ne", "")).strip()
    body = str(data.get("summary_ne", "")).strip()
    if head and body and _DEVANAGARI.search(head) and _DEVANAGARI.search(body):
        return truncate(head, 200), truncate(body, 900)
    return None


# ---- Content -------------------------------------------------------------------

def template_content(article: dict) -> tuple[str, str]:
    """Headline + summary built purely from the source data."""
    headline = truncate(article["title"], 140)
    summary = truncate(strip_html(article["summary"]), 280)
    # Hacker News items often only contain a "Comments" link — don't post that.
    if len(summary) < 20:
        summary = f"Read the full story at {clean_source(article['source'])}."
    return headline, summary


def llm_content(article: dict) -> tuple[str, str, int, tuple[str, str] | None]:
    """Rewrite, score and translate the article in ONE call. Raises on any problem."""
    data = _chat(SYSTEM_PROMPT, (
        f"Category: {article['category']}\n"
        f"Title: {article['title']}\n"
        f"Source: {article['source']}\n"
        f"Text: {strip_html(article['summary']) or '(no text, title only)'}"
    ))
    headline = str(data.get("headline", "")).strip()
    summary = str(data.get("summary", "")).strip()
    if not headline or not summary:
        raise ValueError("LLM JSON missing headline or summary")
    # The model sometimes writes the English fields in Nepali too. Never let Nepali
    # into the English version: fall back to the source's own text for that field.
    if is_nepali(headline) or is_nepali(summary):
        print("[generator] LLM put Nepali in an English field; using source text for it")
        source_headline, source_summary = template_content(article)
        headline = source_headline if is_nepali(headline) else headline
        summary = source_summary if is_nepali(summary) else summary
    try:
        score = int(data.get("score", 10))
    except (TypeError, ValueError):
        score = 10  # unreadable score: don't drop the story over it
    return truncate(headline, 140), truncate(summary, 600), score, _nepali(data)


def translate(headline: str, summary: str) -> tuple[str, str] | None:
    """Nepali translation of an existing post's headline + summary. None on any problem."""
    try:
        return _nepali(_chat(TRANSLATE_PROMPT, f"Headline: {headline}\nSummary: {summary}"))
    except Exception as exc:
        print(f"[generator] translation failed ({exc.__class__.__name__}: {exc})")
        return None


def build_post(article: dict, domain: str) -> dict | None:
    """Build the final post dict.

    Returns None only when the LLM rated the story below MIN_SCORE. Any LLM
    error falls back to the template, so a post is otherwise always produced.
    """
    headline = summary = nepali = None
    if llm_available():
        try:
            headline, summary, score, nepali = llm_content(article)
            if score < MIN_SCORE:
                print(f"[generator] LLM score {score} < {MIN_SCORE}, skipping: {article['title']}")
                return None
            print(f"[generator] used LLM rewrite (score {score}{', +Nepali' if nepali else ''})")
        except Exception as exc:
            print(f"[generator] LLM failed ({exc.__class__.__name__}: {exc}); using template")
    if headline is None:
        headline, summary = template_content(article)
        if not os.environ.get("LLM_API_KEY", "").strip():
            print("[generator] no LLM_API_KEY; using template")

    post = {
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
    if nepali:
        post["headline_ne"], post["summary_ne"] = nepali
    return post
