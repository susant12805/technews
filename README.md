# Tech News

Tech News publishes the biggest stories in **AI, tech, science, business, gaming, entertainment and music** to **your own domain**, as they break.

Every 20 minutes, a GitHub Action checks 22 RSS feeds. Every new story that passes a quality filter is rewritten into a short original post (with an LLM if you've set a key, otherwise with a plain template) and saved as static JSON. A Chrome extension reads that JSON and shows the latest headlines. Clicking one opens the full post on your site.

No server, no database, no paid services. The only optional cost is the LLM API.

## Architecture

```
GitHub Actions (cron "*/20 * * * *")
  │
  ▼
automation/ (Python 3.12)
  fetcher.py   -> 22 RSS feeds (fetched in parallel) -> normalize -> candidates
  main.py      -> quality filter: fresh? not filler? on-topic? not a duplicate?
                  -> caps (per run / per category / per day)
                  -> write site/posts/<id>.json for EVERY story that passes
                  -> rebuild site/feed.json (latest 100, newest first)
  generator.py -> LLM rewrite + newsworthiness score (optional) | template fallback
  │
  ▼ git commit + push (only when something was posted)
Vercel redeploys automatically
  │
  ▼
site/ served over HTTPS with CORS headers
  ├── feed.json          <- "API" consumed by the extension
  ├── index.html         <- / = home page, /#music = a section, /?slug=<id> = one story
  ├── posts/<id>.json    <- every post ever made
  ├── vercel.json        <- Access-Control-Allow-Origin: * (Vercel)
  └── _headers           <- same header for Cloudflare Pages
  │
  ├──► extension/ (Chrome MV3): popup lists headlines, refreshes every 15 min
  └──► visitors on the domain read the stories
```

**The LLM never invents news.** It only gets the category, title, source name and summary text that were actually fetched. It's told to use only those facts, and it runs at temperature 0. If the call fails in any way (bad key, timeout, malformed reply), the post is built from the source text instead, and the run still succeeds.

## What counts as "great news"

A static site has no server that a feed could notify, so the closest free option is to check often. The Action runs every 20 minutes, which in practice means 20–30 minutes because GitHub can start late (every 20 rather than 15 keeps it under Vercel's daily deploy limit). Each run publishes **every** new story that passes these checks:

| Check | Rule |
|---|---|
| Fresh | Published within the last `MAX_AGE_HOURS` (12) |
| Not filler | Titles matching deals and sales, puzzle hints (Wordle and similar), horoscopes, guides and codes, recaps, "how to watch", "…: Watch" clips, podcasts and newsletters are skipped |
| On topic | General feeds (The Verge, Ars Technica, Hacker News) must match a tech keyword |
| Popular | Hacker News comes from its front page, filtered to stories with 200+ points |
| Not a duplicate | Skipped if its title overlaps at least 50% with a recently posted story, e.g. the same news from another outlet |
| **LLM score** (only with a key) | The rewrite call also rates newsworthiness from 1 to 10, at no extra cost. Stories below `LLM_MIN_SCORE` (6) are skipped. This is the best filter: without a key, celebrity gossip and fluff that doesn't match a pattern still gets through. |
| Volume caps | At most 6 posts per run, 2 per category per run, and 15 per category per day. A story that hits a cap waits for the next run, as long as it's still fresh. |

## Categories and sources

| Category | Feeds |
|---|---|
| AI | TechCrunch AI, MIT Technology Review AI, OpenAI News |
| Tech | The Verge*, Ars Technica*, Hacker News front page (200+ points)* |
| Science | New Scientist, Ars Technica Science, NASA |
| Business | BBC Business, TechCrunch Startups |
| Gaming | Polygon, Eurogamer, Kotaku |
| Entertainment | Variety, Deadline, The Hollywood Reporter, BBC Entertainment & Arts |
| Music | Pitchfork News, Billboard, Rolling Stone Music, Consequence |

\* keyword-filtered, because these feeds mix topics.

## Setup

### 1. Push the repo to GitHub
```bash
git add -A && git commit -m "initial commit"
git remote add origin https://github.com/<you>/<repo>.git
git push -u origin main
```
In the repo, check that **Settings → Actions → General → Workflow permissions** allows "Read and write". The workflow also asks for `contents: write` itself.

### 2. Deploy `site/` to Vercel
Vercel dashboard → **Add New… → Project → Import** your GitHub repo, then set:
- **Root Directory:** `site` (click *Edit* next to it)
- **Framework Preset:** Other
- **Build Command:** *(leave empty / override to nothing)*
- **Output Directory:** *(leave empty, so `site/` is served as-is)*

Deploy, then go to **Project → Settings → Domains** and add your domain, or a subdomain such as `news.yourdomain.com`. Because the domain is already on Vercel, DNS is set up automatically. From then on, every commit the Action pushes redeploys the site.

`site/vercel.json` adds the `Access-Control-Allow-Origin: *` header the extension needs, and stops `feed.json` from being cached stale. (`site/_headers` does the same job on Cloudflare Pages and is ignored by Vercel.)

> **Deploy limits.** Each commit is one deployment. Vercel's Hobby plan has a daily deployment limit (100 per day at the time of writing; check their current limits). The workflow runs every 20 minutes, which is at most 72 deployments a day, leaving room for your own pushes. The Hobby plan is also meant for non-commercial use, so check Vercel's terms if you plan to run ads.
>
> **If deployments show "Blocked".** On the Hobby plan, Vercel can refuse Git deployments of a **private** repo when the commit author isn't you, and the Action commits as `github-actions[bot]`. Fix it in one of these ways:
> - make the repo public, or
> - in `publish.yml`, set `git config user.name` / `user.email` to your own name and the email on your GitHub account.
>
> *Cloudflare Pages also works (output directory `site`, no build command), but its free plan has a monthly build limit that this schedule can exceed.*

### 3. Domain
The site's domain is **`https://tech.susantgyawali.com.np`**. It's set in:

| File | Setting |
|---|---|
| `.github/workflows/publish.yml` | `SITE_DOMAIN: https://tech.susantgyawali.com.np` |
| `extension/config.js` | `const SITE_DOMAIN = "https://tech.susantgyawali.com.np";` |
| `extension/manifest.json` | `"host_permissions": ["https://tech.susantgyawali.com.np/*"]` |
| `automation/main.py` | fallback default used when `SITE_DOMAIN` isn't set |

To move to another domain, change all four. Posts that already exist keep their old `post_url`.

### 4. (Recommended) Add an LLM key
Repo → **Settings → Secrets and variables → Actions → New repository secret**
- Name: `LLM_API_KEY`, value: your key.

The key turns on cleaner rewritten summaries **and** the newsworthiness score, which is what really keeps out low-value stories. The defaults are OpenAI with `gpt-4o-mini`, which costs very little at this volume. To use any other OpenAI-compatible provider (Groq, OpenRouter, Together, a local server, etc.), change `LLM_BASE_URL` and `LLM_MODEL` in `publish.yml`. Raise or lower `LLM_MIN_SCORE` to make the filter stricter or looser.

### 5. Load the Chrome extension
1. Open `chrome://extensions`
2. Turn on **Developer mode** (top right)
3. Click **Load unpacked** and select the `extension/` folder
4. Pin it and click the icon

After editing extension files, press the reload ↻ button on its card.

### 6. Verify
```bash
python3 -m venv .venv && .venv/bin/pip install -r automation/requirements.txt
.venv/bin/python automation/main.py          # posts every great new story (max 6)
.venv/bin/python automation/main.py          # never re-posts; only newer/capped stories
cd site && python3 -m http.server 8000       # open http://localhost:8000
```
- The output lists each posted story and a summary of what was skipped and why.
- On GitHub: **Actions → Publish news → Run workflow**, then check that a "post: news update" commit appears.
- Open the extension popup. It should list your posts. Until the site is live on the domain, the popup shows its offline message.

To start fresh before going live: `rm site/posts/*.json site/feed.json site/.posted_state.json`

## Customization

| What | Where |
|---|---|
| Feeds | `FEEDS` in `automation/fetcher.py`: `(category, url, keyword_filter)` |
| New category | Add feeds with the new category name in `fetcher.py`, then add an entry to `CATEGORIES` in `site/index.html` (label, title, blurb, color) |
| Filler patterns | `LOW_VALUE_RE` / `WATCH_CLIP_RE` in `automation/main.py` |
| Freshness, caps, duplicate sensitivity | `MAX_AGE_HOURS`, `MAX_POSTS_PER_RUN`, `MAX_PER_CATEGORY_PER_RUN`, `DAILY_CAP_PER_CATEGORY`, `DUPLICATE_SIMILARITY` at the top of `automation/main.py` |
| LLM strictness | `LLM_MIN_SCORE` in `publish.yml` (1–10) |
| Keywords for general feeds | `KEYWORDS` in `automation/fetcher.py` |
| Feed size | `FEED_SIZE = 100` in `automation/main.py` |
| Popup item count | `MAX_ITEMS = 15` in `extension/popup.js` |
| Schedule | `cron` in `.github/workflows/publish.yml` (GitHub's minimum is every 5 minutes) |

### About timing
GitHub's free scheduled workflows can start several minutes late (sometimes more at busy times), and they pause after 60 days without repo activity. Regular commits normally count as activity. For exact timing, run it from any Linux box/VPS with cron instead:

```cron
*/15 * * * * cd /path/to/repo && git pull -q && SITE_DOMAIN=https://yourdomain.com .venv/bin/python automation/main.py && git add site && (git commit -qm "post: news update" || true) && git push -q
```

## Design decisions
- **Polling, not push.** RSS has no free "notify me" for static sites, so the system checks every 20 minutes and posts everything good it finds, not one story per hour.
- **Keyword matching is whole-word**, not substring. A plain substring check for `ai` would match "s**ai**d" and "em**ai**l". An optional trailing "s" is allowed, so `chip` still matches "chips".
- **MIT Technology Review feed URL**: the original `/topic/artificial-intelligence/rss/` now returns an HTML page. This project uses `/topic/artificial-intelligence/feed`, which returns real RSS.
- **NME was left out of the music feeds**: its feed took about 30 seconds to respond.
- **Thin source text**: Hacker News descriptions are only link boilerplate, which is stripped. Template summaries end at a whole word, and when there's nothing left they say "Read the full story at …" instead of making something up.
- **State** (`site/.posted_state.json`) remembers every story already posted *or rejected* (so rejected ones aren't re-checked), recent titles for duplicate detection, and today's per-category counts. It's trimmed so it doesn't grow forever. It's publicly served, which is harmless because it holds only URL hashes and headlines. Move it out of `site/` if you prefer.
- **`feed.json` is rebuilt from `site/posts/`** whenever something is posted. Older posts drop out of the feed, but `/?slug=<id>` still finds them through `posts/<id>.json`.
- **News images**: taken from the RSS entry when present, otherwise from the article page's `og:image`. Only `https` images are kept. Images are hotlinked from the publisher, not copied. If an image is missing or blocked, the site shows a graphic cover with the publisher's name.
- **Site design**: a modern magazine layout on an off-white paper background with black ink, with cerulean and neon rose as accents. Headlines use Bricolage Grotesque and body text uses Schibsted Grotesk. The home page has a top story, a numbered "Latest" row, and one section per category that alternates black and paper. The article page shows the headline, image and summary, plus a prominent link to the original. Full article text is never copied. This replaces the dark `#0d1117` theme in the original spec.
- **The extension domain is set in one place** (`extension/config.js`), plus the manifest, which can't read variables. The popup only opens URLs on that domain.
- **JSON files are written atomically** (temp file + rename), so a crashed run can't leave a half-written feed.
- **No extension icons** are included, so Chrome shows a default letter icon. To add your own, place PNGs in `extension/` and add an `"icons"` key to the manifest.
- The code is compatible with Python 3.9+, so it runs on stock macOS. CI uses 3.12.
