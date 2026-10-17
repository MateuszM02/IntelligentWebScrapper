# MM-Scraper

Paste a URL (a page of job offers, a shop category, ...) and get a table you can sort,
filter and export to CSV / Excel / JSON. It runs **locally** on your computer; nothing is sent
anywhere except the websites you scrape and, once per new site, a trimmed copy of one page
to the Claude CLI.

Desktop first (Windows, macOS, Linux). Android comes later.

## Install

Everything (uv, Python 3.12, Chromium) is installed for you. At the end the installer also
offers to install **Git** and the **Claude CLI** if they are missing, and to log in to Claude.
Answer Enter for yes, `n` for no. Set `MM_SCRAPER_AUTO_INSTALL=1` to install both without asking
(login is never automatic: it opens your browser).

No Git yet? On the GitHub page of the repository choose *Code → Download ZIP*, unzip it and run
`install.ps1` (Windows) or `sh install.sh` (macOS / Linux) from the `MM-Scraper` folder.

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

The [Claude CLI](https://docs.claude.com/en/docs/claude-code) writes the extraction recipe for each
new site using your subscription (no API tokens). Without it, pages that already contain
structured data (JSON-LD), JSON files, PDF tables and sites you have scraped before still work.

**Update:** `git pull` (or download the ZIP again), then run the installer again. Check that you have the new
build with `mm-scraper --version`. If `git pull` says "Already up to date" but `git log -1` doesn't show the latest
commit, you pulled before it was pushed: pull again.

## Use

```
mm-scraper                      # opens the UI at http://127.0.0.1:8765
mm-scraper scrape URL           # one-off from the terminal -> CSV
mm-scraper doctor               # checks Claude CLI + browser
mm-scraper setup                # (re)download Chromium
```

In the UI: paste a web address, **or the path of a file or folder**, or press **Choose file…**
(drag and drop works too), then **Scrape**. Under *Options* you can set the number of pages and
the maximum number of records, keep only certain fields, leave some out, force the browser, or
ask Claude for a fresh recipe.

Terminal examples:

```
mm-scraper scrape https://example.com/jobs --max-pages 10 --format xlsx -o jobs.xlsx
mm-scraper scrape https://example.com/jobs --max-records 300          # "show more" / endless scroll sites
mm-scraper scrape https://shop.example/laptops --fields title,price,url --exclude description
mm-scraper scrape "C:\Users\me\Downloads\offers.html"               # a page saved from the browser
mm-scraper scrape ~/Documents/price-list.pdf
mm-scraper scrape ~/Downloads/saved-pages/ --format xlsx -o all.xlsx   # every file in a folder
mm-scraper scrape localhost:3000/jobs                                  # your own local site
```

### Pages, "show more" buttons and endless scroll

Lists come in four shapes and all are handled:

- **Numbered pages / "Next" links** (`?page=2`, `?pn=2`, `/page/2/`, "Next", "Następna"): the
  pattern is learned from the page; when the site shows no pagination at all, common
  parameters (`page`, `pn`, `p`, `pageNumber`, `strona`) are tried. *Max pages* limits this.
  A page with nothing new ends the crawl.
- **A pager without addresses** (buttons or list items "1 2 3 … 12" and an arrow, as on
  bulldogjob.pl): the headless browser clicks the next number / arrow, page after page, up to
  *Max pages*. Links that only the page's own JavaScript honours are clicked the same way.
- **"Show more" / "Pokaż więcej ofert" as a link** (`<a href=".../page,2">`, as on bulldogjob.pl; sites
  often serve crawlers such a plain pre-rendered page): the link is followed like any "next" link, page
  after page, over plain HTTP. If the link only appears in the browser and clicking it changes nothing,
  its address is opened instead and the page number in it is counted up. Pages that refuse plain HTTP
  are fetched with the browser. *Max pages* limits this.
- **"Show more" / "Rozwiń" buttons and endless scroll**: the browser clicks the button (in
  English, Polish, German, French and Spanish) and scrolls until nothing new appears. Without a
  *Max records* value it stops at 200 records (`MM_SCRAPER_PROGRESSIVE_RECORDS`); a larger *Max pages*
  raises that to *first batch × Max pages* (one page = one batch), unless you set the variable yourself.
  A cookie banner is answered first ("reject / only necessary" if offered, else "accept"), because some
  pages keep their buttons inert until then, and buttons are pressed like a mouse does.
- **Lists that drop old items while you scroll** (virtualised lists): every item is copied when
  it is first seen, so nothing is lost.
- **Max records** is a hard cap for every kind of site (the result is trimmed to it, and no
  further pages are fetched). Setting *Max pages* to 1 and leaving *Max records* empty means
  "just this one page".

### Local files

| You give | What happens |
|---|---|
| `.html` / `.htm` | Read like a web page (encoding detected; the original address in `saved from url` is used to reuse the site's recipe). Save the page *after* it fully loaded. |
| `.mhtml` / `.mht` | Same, from the single-file "Web Archive" format. |
| `.pdf` | Tables are extracted directly (free). Otherwise the text goes to Claude, which returns the records. Scanned PDFs (images only) are not supported yet: no OCR. |
| `.json` | The list of records inside is used directly. |
| `.txt` / `.md` | Claude finds the repeated records in the text. |
| a folder | Every supported file in it (not sub-folders, up to 200), with a `source_file` column. |

### When a site still loads only the first batch

The log says what the browser did. Look for these lines:

```
Browser pass: 3 clicks, 1 page(s), list of 50 items [...], 0 JSON responses copied; no new records (page 1 had 50).
Control pressed 3x: <a href=https://.../page,2> 'Pokaż więcej ofert'. HTML: <a class="..." href="...">...
Nothing more could be loaded: still 50 items. The page's 'show more' control or pager did not respond to clicks...
```

The second line names the control that was pressed (tag, address and its HTML), which is what is needed
to teach the scraper another kind of control. Claude is not asked for a schema when the page did not grow.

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

Pagination is detected from the page itself (see above), with a polite delay between requests.
Items are de-duplicated by URL.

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
| `MM_SCRAPER_PROGRESSIVE_RECORDS` | `200` | Record limit for "show more" / scroll sites when you set none |
| `MM_SCRAPER_SCROLL_PAUSE_MS` | `1200` | Wait after each click / scroll for new items to appear |
| `MM_SCRAPER_SKIP_BROWSER` | unset | `1` = installer skips the Chromium download |
| `MM_SCRAPER_AUTO_INSTALL` | unset | `1` = installer installs Git / Claude CLI without asking |
| `MM_SCRAPER_NO_EXTRAS` | unset | `1` = installer never offers Git / Claude CLI |

## Safety and limits

- The UI listens on `127.0.0.1` only and rejects requests with a foreign `Host`/`Origin`, so
  websites you visit can't talk to it.
- Page content is treated as untrusted: the Claude CLI runs with every tool disabled.
- CSV / Excel exports neutralise cells starting with `=`, `+`, `@`, `-` so scraped text can't run as a formula.
- `robots.txt` is respected by default (a checkbox turns it off).
- **Not magic.** Sites behind logins, captchas or serious bot protection (Cloudflare, DataDome)
  may refuse to be scraped; there are no bypass tricks built in. No tool can scrape *any* website.
- Uploaded files are stored in the app-data folder for 7 days and then removed.
- Check each site's terms of use. Job listings can contain personal data (GDPR applies to you).

## Develop

```
cd MM-Scraper
uv venv && uv pip install -e ".[dev]"
uv run pytest            # uses a fake Claude CLI and a local test site; no network needed
mm-scraper setup         # once, to also run the real-browser tests
```

CI runs the tests on Windows, macOS and Linux (`.github/workflows/mm-scraper.yml`),
including real headless-browser tests (show more, endless scroll) and a smoke test of both
installers that really installs the Claude CLI (and Git on Windows).

## Roadmap

- **Next:** detail-page following, scheduled re-scrapes with "new since last time" and price drops,
  ranking offers against your criteria.
- **Later:** Android (plain-HTTP tier first; Chromium via Crawl4AI is the hard part there),
  schema sync between devices, double-click installers.
