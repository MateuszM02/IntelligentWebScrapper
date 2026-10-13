# MM-Scraper

Paste a URL (a page of job offers, a shop category, ...) and get a table you can sort,
filter and export to CSV / Excel / JSON. It runs **locally** on your computer; nothing is sent
anywhere except the websites you scrape and, once per new site, a trimmed copy of one page
to the Claude CLI.

Desktop first (Windows, macOS, Linux). Android comes later.

## Install

You need Git. Everything else (uv, Python 3.12, Chromium) is installed for you.

**Windows** (PowerShell):

```powershell
git clone https://github.com/MateuszM02/MyMobileApps
powershell -ExecutionPolicy Bypass -File MyMobileApps\MM-Scraper\install.ps1
```

**macOS / Linux**:

```sh
git clone https://github.com/MateuszM02/MyMobileApps
sh MyMobileApps/MM-Scraper/install.sh
```

(The repo is private, so `git clone` asks you to sign in to GitHub the first time.)

Optional but recommended: install the [Claude CLI](https://docs.claude.com/en/docs/claude-code)
and run `claude` once to log in. It writes the extraction recipe for each new site using your
subscription (no API tokens). Without it, pages that already contain structured data
(JSON-LD) and sites you have scraped before still work.

**Update:** `git pull`, then run the installer again.

## Use

```
mm-scraper                      # opens the UI at http://127.0.0.1:8765
mm-scraper scrape URL           # one-off from the terminal -> CSV
mm-scraper doctor               # checks Claude CLI + browser
mm-scraper setup                # (re)download Chromium
```

In the UI: paste a URL, press **Scrape**. Under *Options* you can set the number of pages,
keep only certain fields, leave some out, force the browser, or ask Claude for a fresh recipe.

Terminal examples:

```
mm-scraper scrape https://example.com/jobs --max-pages 10 --format xlsx -o jobs.xlsx
mm-scraper scrape https://shop.example/laptops --fields title,price,url --exclude description
```

## How it works

Cheapest method first:

1. **Structured data (free).** Many job boards and shops embed their records as JSON
   (schema.org `JobPosting` / `Product` JSON-LD, or Next.js `__NEXT_DATA__`). If found, that is used directly.
2. **Cached recipe (free).** If you've scraped this kind of page on this site before, the saved
   CSS-selector schema is reused. No LLM.
3. **Ask Claude once.** The page is trimmed (scripts removed, repeated items cut to a few
   examples) and sent to `claude -p` with all tools disabled. Claude returns a CSS schema; it is
   validated against the page (must find items and fill most fields), retried once with feedback
   if weak, then cached per site and page type.

Pages are fetched over plain HTTP first. If the page is an empty JavaScript shell (or HTTP is
blocked), the **headless browser** ([Crawl4AI](https://github.com/unclecode/crawl4ai) +
Chromium) loads it, scrolls to trigger lazy loading, and the same extraction runs on the result.

Pagination follows the schema's "next page" link (or `rel=next`), up to *Max pages*, with a
polite delay, stopping when a page has nothing new. Items are de-duplicated by URL.

If a site changes its layout, the cached recipe stops matching; the app notices and
asks Claude for a new one automatically.

## Where data lives

SQLite database in your OS app-data folder (`mm-scraper`), or set `MM_SCRAPER_HOME`.
`mm-scraper doctor` prints the exact path.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `MM_SCRAPER_MODEL` | `sonnet` | Claude model alias passed to the CLI (`sonnet` = newest Sonnet) |
| `MM_SCRAPER_CLAUDE_BIN` | `claude` | Path or name of the Claude CLI |
| `MM_SCRAPER_DELAY` | `1.5` | Seconds between page requests |
| `MM_SCRAPER_HOME` | OS app-data | Where the database lives |
| `MM_SCRAPER_SKIP_BROWSER` | unset | `1` = installer skips the Chromium download |

## Safety and limits

- The UI listens on `127.0.0.1` only and rejects requests with a foreign `Host`/`Origin`, so
  websites you visit can't talk to it.
- Page content is treated as untrusted: the Claude CLI runs with every tool disabled.
- CSV / Excel exports neutralise cells starting with `=`, `+`, `@`, `-` so scraped text can't run as a formula.
- `robots.txt` is respected by default (a checkbox turns it off).
- **Not magic.** Sites behind logins, captchas or serious bot protection (Cloudflare, DataDome)
  may refuse to be scraped; there are no bypass tricks built in. No tool can scrape *any* website.
- Check each site's terms of use. Job listings can contain personal data (GDPR applies to you).

## Develop

```
cd MM-Scraper
uv venv && uv pip install -e ".[dev]"
uv run pytest            # uses a fake Claude CLI and a local test site; no network needed
mm-scraper setup         # once, to also run the real-browser tests
```

CI runs the tests on Windows, macOS and Linux (`.github/workflows/mm-scraper.yml`),
including a real headless-browser test and a smoke test of both installers.

## Roadmap

- **Next:** detail-page following, scheduled re-scrapes with "new since last time" and price drops,
  ranking offers against your criteria.
- **Later:** Android (plain-HTTP tier first; Chromium via Crawl4AI is the hard part there),
  schema sync between devices, double-click installers.
