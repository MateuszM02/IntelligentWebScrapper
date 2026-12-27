# IntelligentWebScraper

Paste a URL (a page of job offers, a shop category, ...) and get a table you can sort,
filter and export to CSV / Excel / JSON. It runs **locally** on your computer; nothing is sent
anywhere except the websites you scrape and, once per new site, a trimmed copy of one page
to the AI you chose (Claude, ChatGPT or Antigravity).

Desktop first (Windows, macOS, Linux). Android comes later.

**Quick start** (Windows; macOS / Linux below):

```powershell
git clone https://github.com/MateuszM02/IntelligentWebScrapper
powershell -ExecutionPolicy Bypass -File IntelligentWebScrapper\install.ps1
intelligent-web-scraper                       # in a new terminal: opens the app in your browser
```

**Contents:** [Install](#install) · [Update](#update) · [Uninstall](#uninstall) · [Use](#use) ·
[How it works](#how-it-works) · [Where data lives](#where-data-lives) · [Settings](#settings-environment-variables) ·
[Safety and limits](#safety-and-limits) · [Develop](#develop) · [Roadmap](#roadmap)

## Install

Everything (uv, Python 3.12, Chromium) is installed for you. Then the installer asks which AI to use:

| AI | Through | What you need |
|---|---|---|
| Claude | Claude CLI (`claude -p`) | a Claude subscription |
| ChatGPT | Codex CLI (`codex exec`) | a ChatGPT subscription |
| Antigravity | Antigravity CLI (`agy`) | your Google account (`agy login`, uses Google AI Pro / Antigravity pool) |

The choice is saved in the data folder (`settings.json`). Change it any time with `intelligent-web-scraper provider`. Finally the installer offers to install
**Git** and the chosen AI's CLI if they are missing, and to log in.
Answer Enter for yes, `n` for no. Set `INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL=1` to install both without asking
(login is never automatic: it opens your browser), and `INTELLIGENT_WEB_SCRAPER_PROVIDER=claude|chatgpt|antigravity`
to choose the AI without being asked.

No Git yet? On the GitHub page of the repository choose *Code → Download ZIP*, unzip it and run
`install.ps1` (Windows) or `sh install.sh` (macOS / Linux) from the `IntelligentWebScrapper-main` folder.

**Windows** (PowerShell):

```powershell
git clone https://github.com/MateuszM02/IntelligentWebScrapper
powershell -ExecutionPolicy Bypass -File IntelligentWebScrapper\install.ps1
```

**macOS / Linux**:

```sh
git clone https://github.com/MateuszM02/IntelligentWebScrapper
sh IntelligentWebScrapper/install.sh
```

(The repo is private, so `git clone` asks you to sign in to GitHub the first time.)

The AI writes the extraction recipe for each new site with its strong model:
Claude `sonnet`, ChatGPT `gpt-6.2-sol`, Antigravity `gemini-4-neon-high` (JobFinder also uses the fast ones:
`haiku`, `gpt-6-luna`, `gemini-4-hydrogen-low`). Without an AI, pages that already contain
structured data (JSON-LD), JSON files, PDF tables and sites you have scraped before still work.

## Update

Run `intelligent-web-scraper update` (`--dry-run` previews, `--force` discards local git edits or forces reinstall) from any terminal. It pulls clean git checkouts (or downloads the release archive for ZIP installs), re-runs the installer, refreshes shell completions, and prints release notes from `CHANGELOG.md`. You can also pull manually and re-run `install.sh` / `install.ps1`. `intelligent-web-scraper version` (and `--version`) shows your current version, git commit/branch, and install source check. Whenever `intelligent-web-scraper` starts (`serve`, `scrape`, `doctor`) it checks for a newer version and says what to run, e.g.:

```
WARNING: you are using IntelligentWebScraper 0.2.0 instead of the newest 0.3.0 (on GitHub). Update with: git -C "C:\...\IntelligentWebScrapper" pull, then powershell -ExecutionPolicy Bypass -File "C:\...\IntelligentWebScrapper\install.ps1"
```

It compares with the folder it was installed from (you pulled but did not re-run the installer) and
with GitHub (you have not pulled yet; uses that folder's git checkout and your git login, with a
6-second timeout, never asks for a password). `INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK=1` turns the GitHub part off.

## Uninstall

Run the uninstaller from the same folder; it reverses the installer.

```powershell
powershell -ExecutionPolicy Bypass -File IntelligentWebScrapper\uninstall.ps1
```

```sh
sh IntelligentWebScrapper/uninstall.sh
```

It always removes the `intelligent-web-scraper` command, the Chromium it downloaded (unless another
Playwright program still uses it), the desktop shortcut, and every saved `INTELLIGENT_WEB_SCRAPER_*`
environment variable (Windows: your user's, and the computer's when run as administrator;
macOS / Linux: lines in `~/.profile`, `~/.bashrc`, `~/.zshrc`, fish's `config.fish`, ...).
It asks first (Enter = yes) before deleting your scrape history, saved recipes and AI choice, and before
removing the tools other programs may use too: the Claude CLI, Codex CLI, Antigravity CLI (`agy`), Git and uv (with its Python and cache).
Your Claude, Codex, and Antigravity settings and logins (`~/.claude`, `~/.codex`, `~/.gemini`) stay. `~/.local/bin` leaves PATH once it is empty.
Set `INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL=1` to answer yes to everything. Afterwards you can delete the folder.

## Use

The installers also register **zsh, bash, and PowerShell tab autocompletion** (removed cleanly by the uninstallers).

```
intelligent-web-scraper                      # opens the UI at http://127.0.0.1:8765
intelligent-web-scraper help [command]       # formatted help list (also: -h / --help)
intelligent-web-scraper version              # version, git commit, and install path check
intelligent-web-scraper update [--dry-run]   # pull updates and refresh the install
intelligent-web-scraper scrape URL -n 200    # one-off from the terminal -> CSV (-n = how many records)
intelligent-web-scraper config list          # list/get/set/reset settings.json overrides
intelligent-web-scraper schemas list         # list/inspect/clear cached extraction schemas
intelligent-web-scraper history [show <id>]  # list recent scrape jobs or inspect a job log
intelligent-web-scraper export <id>          # re-export a previous job to csv / json / xlsx
intelligent-web-scraper doctor               # checks the AI + browser + version health
intelligent-web-scraper provider             # choose the AI: claude, chatgpt or antigravity
intelligent-web-scraper setup                # (re)download Chromium
intelligent-web-scraper links URL            # every link of a page, as JSON (for other programs)
intelligent-web-scraper ask --model fast     # one AI call: request on stdin, JSON reply (for other programs)
intelligent-web-scraper completion zsh|bash|pwsh
```

`links` prints `{"url": ..., "tier": "http" | "browser", "links": [{"url": ..., "text": ...}]}`: each address
once, absolute, with the words of the link (or its aria-label / title / image alt). Plain HTTP first; the
browser when the page is blocked, is rendered by JavaScript or shows no links without it. `-o file`
writes the JSON to a file, `--browser` always uses the browser, `--no-robots` ignores robots.txt.
Other programs use it to find their way around a website, e.g. JobFinder to find a job board's
listing pages.

In the UI: paste a web address, **or the path of a file or folder**, or press **Choose file…**
(drag and drop works too), enter **how many records** you want, then **Scrape**. Under *Options*
you can add a page limit, keep only certain fields, leave some out, force the browser, or ask
the AI for a fresh recipe.

### Choosing fields: by meaning or exact names

*Only these fields* / *Leave out these fields* are lists: type a name and press **Add** (or Enter; several
names separated by commas work too), remove one with its **×**. An empty *Only these fields* list keeps every
field. In the terminal they are `--fields title,salary` / `--exclude description`. Names pick columns one of two ways:

- **By meaning** (default; *Only exact matches* off, `--field-match llm`):
  `pay` also finds `salary`, `firma` finds `company`, `salary` can find `salary_min` and `salary_max`.
  **Uses an LLM call** (the AI you chose, once per scrape, again only if new columns show up), and only when
  a name you typed is not an exact column name. If the AI is unavailable, the names are used exactly as typed.
- **Exact names** (*Only exact matches* on, `--field-match exact`): a column is kept / left out only when its
  name is exactly what you typed. **No LLM call.**

Under the checkbox you see the description of the option that is selected.

The *Filter rows…* box above the results table is separate: it shows the rows that contain the text
(any column, ignoring case), right in the page, with no LLM call.

### Limits: records first, pages optional

- **Records** (`-n` / `--max-records`, required): scraping stops once this many are collected.
  Pages hold different numbers of records from site to site, so this is the limit that means
  the same thing everywhere.
- **Max pages** (`--max-pages`, optional, no limit by default): stops after that many pages.
  Every way of getting more counts as a page: a page link, a pager click, a "show more" click.
- With both set, **whichever is reached first** wins. The last log line says which one it was, or
  `No more pages: 72 of the 200 records wanted.` when the list simply ended.

Terminal examples:

```
intelligent-web-scraper scrape https://example.com/jobs -n 500 --format xlsx -o jobs.xlsx
intelligent-web-scraper scrape https://example.com/jobs -n 500 --max-pages 3      # at most 3 pages, even if that is fewer
intelligent-web-scraper scrape https://shop.example/laptops -n 100 --fields title,price,url --exclude description
intelligent-web-scraper scrape "C:\Users\me\Downloads\offers.html" -n 100       # a page saved from the browser
intelligent-web-scraper scrape ~/Documents/price-list.pdf -n 1000
intelligent-web-scraper scrape ~/Downloads/saved-pages/ -n 2000 --format xlsx -o all.xlsx   # every file in a folder
intelligent-web-scraper scrape localhost:3000/jobs -n 50                              # your own local site
```

### How more pages are found

After **every** page the next step is chosen again, because sites switch mechanism along the way
(bulldogjob.pl: a "Pokaż więcej ofert" link on page 1, a numbered pager of buttons from page 2 on):

1. **A link to the next page**, followed over plain HTTP (with the browser if HTTP is refused):
   - a "Next" / "Następna" / "›" link, or `<link rel=next>`;
   - a **"show more" link** (`<a href=".../page,2">Pokaż więcej ofert</a>`);
   - **numbered page links** (`?page=2`, `?pn=2`, `/page/2/`): the pattern is learned from them;
   - **the page number in the address, counted up** (`/s/page,2` → `/s/page,3`) when the page names
     no next page itself, unless it shows a disabled "Next";
   - on page 1 only: the usual parameters (`page`, `pn`, `p`, `pageNumber`, `strona`) are guessed.
2. **The headless browser on the current page**, when no link leads on and the page shows a
   "show more" button or a pager without addresses (on page 1 also for longer lists, which may
   grow on scroll). It answers a cookie banner first ("reject / only necessary" if offered,
   else "accept"), presses buttons the way a mouse does, then:
   - clicks **"show more" / "Rozwiń"** (English, Polish, German, French, Spanish) or **the next
     number / arrow of a pager**, and scrolls, until nothing new appears;
   - copies the JSON the page receives for later pages, and every item as soon as it appears
     (lists that drop old items while you scroll lose nothing);
   - if a "show more" **link** does nothing when clicked, its address goes back to step 1.

A page with nothing new ends the crawl.

### Local files

| You give | What happens |
|---|---|
| `.html` / `.htm` | Read like a web page (encoding detected; the original address in `saved from url` is used to reuse the site's recipe). Save the page *after* it fully loaded. |
| `.mhtml` / `.mht` | Same, from the single-file "Web Archive" format. |
| `.pdf` | Tables are extracted directly (free). Otherwise the text goes to the AI, which returns the records. Scanned PDFs (images only) are not supported yet: no OCR. |
| `.json` | The list of records inside is used directly. |
| `.txt` / `.md` | The AI finds the repeated records in the text. |
| a folder | Every supported file in it (not sub-folders, up to 200), with a `source_file` column. |

### When a site still loads only the first batch

The log says what the browser did. Look for these lines:

```
Browser pass: 3 clicks, 1 page(s), list of 50 items [...], 0 JSON responses copied; 50 records on the page (this page had 50).
Control pressed 3x: <a href=https://.../page,2> 'Pokaż więcej ofert'. HTML: <a class="..." href="...">...
Nothing more could be loaded: still 50 items. The page's 'show more' control or pager did not respond to clicks...
```

The second line names the control that was pressed (tag, address and its HTML), which is what is needed
to teach the scraper another kind of control. The AI is not asked for a schema when the page did not grow.

## How it works

Cheapest method first:

1. **Structured data (free).** Many job boards and shops embed their records as JSON
   (schema.org `JobPosting` / `Product` JSON-LD, or Next.js `__NEXT_DATA__`). If found, that is used directly.
2. **Cached recipe (free).** If you've scraped this kind of page on this site before, the saved
   CSS-selector schema is reused. No LLM.
3. **Ask the AI once.** The page is trimmed (scripts removed, repeated items cut to a few
   examples) and sent to the AI with no tools it could use. It returns a CSS schema; it is
   validated against the page (must find items and fill most fields), retried once with feedback
   if weak, then cached per site and page type.

Pages are fetched over plain HTTP first. If the page is an empty JavaScript shell (or HTTP is
blocked), the **headless browser** ([Crawl4AI](https://github.com/unclecode/crawl4ai) +
Chromium) loads it, scrolls to trigger lazy loading, and the same extraction runs on the result.

Pagination is detected from the page itself (see above), with a polite delay between requests.
Every record links to its own offer in the `url` column: the link the extraction found, or else the card's
own link (the card itself, its first link, or a button that leads to the offer); relative links are made
absolute. Records read from the page's own data often hold only the offer's id or slug (bulldogjob.pl:
`"id": "258861-senior-...-pwc"`): when at least two of the page's cards link to those ids the same way
(`/companies/jobs/{id}`), every record gets its address from that pattern, also the ones loaded later.
When no record in a list has such a link (a price list in a PDF, say), there is no `url` column.
Items are de-duplicated by that URL.

If a site changes its layout, the cached recipe stops matching; the app notices and
asks the AI for a new one automatically.

## Where data lives

SQLite database in your OS app-data folder (`intelligent-web-scraper`), or set `INTELLIGENT_WEB_SCRAPER_HOME`.
`intelligent-web-scraper doctor` prints the exact path.

## Settings (Web UI & environment variables)

Click **Settings** in the localhost web UI (`intelligent-web-scraper` or `intelligentWebScraper`, default `http://127.0.0.1:8765`) to view and edit all runtime settings, manage cached site schemas, and save reusable URL + mandatory/forbidden column presets (`settings.json` / `presets.json` in your data folder). Environment variables override saved settings when set and are badged in the UI.

**Mandatory & forbidden column lists:** Under **Options**, list mandatory columns (`Only these fields`) and forbidden columns (`Leave out these fields`). Columns that match directly (including case/separator normalization) make **0 LLM calls**; the AI checks only unmatched column names, and **skips schema regeneration completely** when cached columns already cover every mandatory column.

| Variable | Default | Meaning |
|---|---|---|
| `INTELLIGENT_WEB_SCRAPER_PROVIDER` | the saved choice | `claude`, `chatgpt` or `antigravity` |
| `INTELLIGENT_WEB_SCRAPER_MODEL` | `strong` | `fast`, `strong` or a model name of the chosen AI |
| `INTELLIGENT_WEB_SCRAPER_CLAUDE_BIN` / `_CODEX_BIN` / `_AGY_BIN` | `claude` / `codex` / `agy` | Path or name of the CLI |
| `INTELLIGENT_WEB_SCRAPER_LLM_TIMEOUT` | `300` | Seconds for one AI call |
| `INTELLIGENT_WEB_SCRAPER_DELAY` | `1.5` | Seconds between page requests |
| `INTELLIGENT_WEB_SCRAPER_HTTP_TIMEOUT` | `30` | Seconds for one HTTP page request |
| `INTELLIGENT_WEB_SCRAPER_SAMPLE_CHARS` | `60000` | Max trimmed HTML chars sent to AI for schema generation |
| `INTELLIGENT_WEB_SCRAPER_UA` | Chrome-like UA | `User-Agent` header sent on HTTP and `robots.txt` requests |
| `INTELLIGENT_WEB_SCRAPER_ACCEPT_LANGUAGE` | `en,pl;q=0.8` | `Accept-Language` header sent on HTTP requests |
| `INTELLIGENT_WEB_SCRAPER_HOME` | OS app-data | Where the database and settings live |
| `INTELLIGENT_WEB_SCRAPER_SCROLL_PAUSE_MS` | `1200` | Wait after each click / scroll for new items to appear |
| `INTELLIGENT_WEB_SCRAPER_SKIP_BROWSER` | unset | `1` = installer skips the Chromium download |
| `INTELLIGENT_WEB_SCRAPER_AUTO_INSTALL` | unset | `1` = installer installs Git / the AI's CLI without asking |
| `INTELLIGENT_WEB_SCRAPER_NO_EXTRAS` | unset | `1` = installer never offers Git / the AI's CLI |
| `INTELLIGENT_WEB_SCRAPER_AUTO_UNINSTALL` | unset | `1` = uninstaller removes everything without asking |
| `INTELLIGENT_WEB_SCRAPER_NO_UPDATE_CHECK` | unset | `1` = don't ask GitHub for a newer version at start |

## Safety and limits

- The UI listens on `127.0.0.1` only and rejects requests with a foreign `Host`/`Origin`, so
  websites you visit can't talk to it.
- Page content is treated as untrusted, and the AI gets our own system prompt, not its CLI's (which
  carries your folders and CLAUDE.md / AGENTS.md files). Claude runs with every tool disabled, MCP servers
  and CLAUDE.md files included; Codex in a
  read-only sandbox, in an empty folder, without its shell tool, your config.toml or MCP servers; Antigravity
  runs via `agy` in an empty folder with slash commands disabled and API keys stripped.
- CSV / Excel exports neutralise cells starting with `=`, `+`, `@`, `-` so scraped text can't run as a formula.
- `robots.txt` is respected by default (a checkbox turns it off): checked for every page, and its
  `Crawl-delay` is kept (capped at 60 s).
- **Login-gated sites:** Detects HTTP 401, redirects to login URLs, short-page password forms, and EN/PL sign-in walls with 0 AI calls. By default (`--login-mode window`) it opens a persistent Chromium window so you can sign in once and reuse the saved session on later runs; `--login-mode fail` aborts immediately. Manage the saved session with `intelligent-web-scraper login <url>`, `intelligent-web-scraper session [status|clear]`, or in **Settings**.
- **Job control & preview:** Stop running jobs (`POST /api/jobs/{id}/cancel`), delete finished jobs (`DELETE /api/jobs/{id}`), export filtered/ordered subsets (`?q=&cols=`) or **Copy TSV**, and preview page 1 with 0 AI calls (`intelligent-web-scraper scrape <url> -n 5 --dry-run` / `POST /api/preview`).
- **Stops instead of pushing on.** Requests to one site are spaced by the delay, also across jobs
  running at once. The first sign a site objects ends the job and keeps what was collected: HTTP 429
  or 503, a refusal (401 / 403) of the browser, or a bot check (captcha) after page 1. A page refused
  over plain HTTP gets one try in the browser, because many sites refuse non-browser clients.
- **Bot checks.** When page 1 shows a captcha to the headless browser, a browser window opens with
  its own profile (no logins of yours); pass the check there if it asks. There are no bypass tricks
  built in, and no tool can scrape *any* website. Don't log in to sites in that window: a ban then
  hits your account, not just the address.
- Uploaded files are stored in the app-data folder for 7 days and then removed.
- Check each site's terms of use. Job listings can contain personal data (GDPR applies to you).

## Develop

```
cd IntelligentWebScrapper
uv venv && uv pip install -e ".[dev]"
uv run pytest            # in parallel; a fake Claude CLI and a local test site, no network needed
uv run pytest -n 0 tests/test_pipeline.py::test_jsonld_needs_no_llm_no_browser_and_no_guessed_pages   # one test
intelligent-web-scraper setup         # once, to also run the real-browser tests
```

CI runs the tests on Windows, macOS and Linux (`.github/workflows/intelligent-web-scraper.yml`),
including real headless-browser tests (show more, endless scroll) and a smoke test of both
installers that really installs the Claude CLI (and Git on Windows).

## Roadmap

- **Next:** detail-page following, scheduled re-scrapes with "new since last time" and price drops,
  ranking offers against your criteria.
- **Later:** Android (plain-HTTP tier first; Chromium via Crawl4AI is the hard part there),
  schema sync between devices, double-click installers.
