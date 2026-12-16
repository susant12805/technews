# Tech News

Tech News publishes the biggest stories in **AI, tech, science, business, gaming, entertainment and music**, plus a separate **Nepal** section, to **your own domain**, as they break.

Every 20 minutes, a GitHub Action checks 22 RSS feeds. Every new story that passes a quality filter is rewritten into a short original post (with an LLM if you've set a key, otherwise with a plain template) and saved as static JSON. A Chrome extension reads that JSON and shows the latest headlines. Clicking one opens the full post on your site.

No server, no database, no paid services. The only optional cost is the LLM API.

## Architecture

```
GitHub Actions (cron "*/20 * * * *")
  │
  ▼
automation/ (Python 3.12)
  fetcher.py   -> 22 RSS feeds (fetched in parallel) -> normalize -> candidates
  trending.py  -> popularity: Google News top stories, outlet coverage, HN points, Google Trends
  main.py      -> quality filter: fresh? not filler? on-topic? not a duplicate? trending?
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

## Hot stories

Every story that passes the quality filters below is published. On top of that, `automation/trending.py` estimates how popular each story is and gives it a **trending score** from free signals:

| Signal | Points |
|---|---|
| Matches a **Google News Top Story** (Technology, Science, Business, Entertainment) | +3 |
| **Covered by several outlets** in our own 22 feeds | +2 per extra outlet (max +4) |
| **Hacker News** front page with 200+ points | +3 |
| Headline contains a current **Google Trends** search term | +2 |

- Posts scoring **3 or more** (`TRENDING_THRESHOLD`) are flagged `"hot": true`, with their score in `"trend"`. The site shows them in the **🔥 Hot right now** section, in the **Hot** tab and with a flame badge. The extension popup marks them too.
- **Stories can turn hot later:** every run re-scores posts from the last `HOT_WINDOW_HOURS` (24), so a story that catches on after it was published gets the Hot label then.
- The site's **top story** is the hottest story from the last 12 hours, or the newest story if none is hot.
- Hot candidates are published first in each run. Stories scoring **6 or more** (`BREAKING_SCORE`) skip the daily per-category cap.
- Headlines are matched as "the same story" by shared *distinctive* words, so rare words like names count far more than common words like "tour" or "2027".
- Preview without posting: `python automation/main.py --dry-run` prints every candidate's verdict and score.

Every story must pass these basic filters to be published:

| Check | Rule |
|---|---|
| Fresh | Published within the last `MAX_AGE_HOURS` (12) |
| Not filler | Titles matching deals and sales, puzzle hints, horoscopes, guides and codes, recaps, "how to watch", "…: Watch" clips, podcasts and newsletters are skipped |
| On topic | General feeds (The Verge, Ars Technica, Hacker News) must match a tech keyword |
| Not a duplicate | Skipped if we already posted the same story, even from another outlet |
| **LLM score** (only with a key) | The rewrite call also rates newsworthiness from 1 to 10. Stories below `LLM_MIN_SCORE` (6) are skipped. |
| Volume caps | At most 6 posts per run, 2 per category per run, and 20 per category per day, spread evenly over the day so categories never go quiet by morning (breaking stories excepted) |

## English / नेपाली (Nepali translation)

Visitors can switch the whole site between **EN** and **नेपाली** using the switch in the top bar. The choice is remembered on their device, and `?lang=ne` links open in Nepali.

- **How translations are made:** when a story is published, one Gemini call returns the English rewrite, the newsworthiness score **and** the Nepali headline and summary (`headline_ne`, `summary_ne` in the post JSON). The prompt translates only our own summary and forbids adding facts.
- **Older posts:** each run also translates up to `TRANSLATE_PER_RUN` (4) recent posts that don't have Nepali yet, within the last `TRANSLATE_WINDOW_HOURS` (72).
- **Free-tier safety:** at most `LLM_CALLS_PER_RUN` (8) calls per run and `LLM_DAILY_BUDGET` (200) per day, tracked in the state file. If Gemini answers "429 too many requests", the run stops calling it and falls back to English template posts. Nothing breaks.
- **In Nepali mode:** menus, sections, dates and numbers are in Nepali (formatted by hand, because browsers often lack Nepali locale data). Translated stories show an "AI-translated" note. Untranslated ones show in English with a short explanation. Publisher names stay as they are.
- **Setup:** create a key at https://aistudio.google.com (Get API key) and save it as the GitHub secret `LLM_API_KEY`. The model is set by `LLM_MODEL` in `publish.yml`.
- The Chrome extension popup stays in English.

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
| **Nepal** (own tab) | The Kathmandu Post (world section skipped), OnlineKhabar English, Nepali Times, Khabarhub, The Rising Nepal |

\* keyword-filtered, because these feeds mix topics.

**Nepal is a separate section.** Its stories have their own tab (`/#nepal`), with their own top story, Hot section and Latest row. On the home page they appear as a Nepal section, and they're kept out of the global top story, Hot section, Latest row and ticker (`SEPARATE` in `site/index.html`). Nepal "hot" detection also counts how many publishers Google News lists for the same story (`COVERAGE_SEARCHES` in `trending.py`). The Kathmandu Post feed has no dates, so the date is read from each link (`date_from_url` in `fetcher.py`).

Checked but unusable (no working RSS feed): The Himalayan Times, Republica, Kantipur, Nepal Press, TechLekh, Gadgetbyte Nepal.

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

### 2b. Deploy from the workflow, not on every push (required at this run frequency)
The automation commits every few minutes, and Vercel's Hobby plan allows only about 100 deployments a day. Even deployments skipped by an "ignored build step" appear to count. So Vercel must **not** deploy on every push. Instead, the workflow deploys with the Vercel CLI, at most every 20 minutes and only when the site changed, or after 5 minutes for a breaking story (`automation/deploy_gate.py`, which records the last deployment in `deploy_state.json`).

1. Keep **one** Vercel project for this repo (delete any duplicate). Each connected project deploys every commit.
2. In that project: **Settings → Git → Disconnect**, so pushes no longer deploy. The domain and the Root Directory (`site`) stay as they are.
3. Create a token at **vercel.com/account/tokens**.
4. Add three GitHub Actions secrets:
   - `VERCEL_TOKEN`: the token
   - `VERCEL_PROJECT_ID`: Project → Settings → General → Project ID
   - `VERCEL_ORG_ID`: your account's or team's ID (Account/Team Settings → General → "Vercel ID" / Team ID)

Without these secrets the deploy step is skipped.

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
| Freshness and caps | `MAX_AGE_HOURS`, `MAX_POSTS_PER_RUN`, `MAX_PER_CATEGORY_PER_RUN`, `DAILY_CAP_PER_CATEGORY`, `BREAKING_SCORE` at the top of `automation/main.py` |
| Trending rules | `TRENDING_THRESHOLD`, signal points and Google News topics at the top of `automation/trending.py` |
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
- **Brand**: the logo mark is "TN." in a black rounded square. The T's arm becomes the N's cerulean diagonal, and the neon rose period stands for "live". The files are `site/logo.svg` (mark), `site/logo-wordmark.svg` (mark plus "Tech News."), `site/logo-512.png`, the favicons (`favicon.svg`, `favicon-32.png`, `apple-touch-icon.png`), `site/og-image.png` (1200×630 link-preview image) and `extension/icons/icon16-128.png`.
- The code is compatible with Python 3.9+, so it runs on stock macOS. CI uses 3.12.
