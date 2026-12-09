# IntelligentWebScrapper UX & Search Customizability Proposals

Summary of UX & cost-optimization upgrades **already shipped** in `v0.20.0–v0.24.0`, plus **prioritized next-phase proposals**.

---

## 1. Implemented Now (`v0.20.0–v0.24.0`)

| Feature | Benefit | Where |
| ------- | ------- | ----- |
| **Localhost Settings UI & `GET/PUT /api/settings`** | All 10 runtime config values (`provider`, `model`, `delay_s`, timeouts, `scroll_pause_ms`, `sample_chars`, CLI binaries, `user_agent`) + write-only Gemini API key are visible, validated, and persisted to `settings.json` on `127.0.0.1` with env-var override badges and live pipeline reload (no server restart). | `config.py`, `server.py`, `static/index.html` |
| **Mandatory & Forbidden Columns Gate (Zero-LLM Fast Path)** | Exact & case/separator-normalized column matches make **0 LLM calls**; LLM checks only unmatched names and skips schema regeneration whenever cached columns already satisfy all mandatory columns. When regeneration is needed, schema prompts explicitly enforce mandatory/forbidden columns. | `collect.py`, `extract.py`, `llm.py`, `crawl.py`, `pipeline.py` |
| **Saved Scrape Presets (`GET/POST/DELETE /api/presets`)** | One-click save/apply/delete of URL + record/page limits + mandatory/forbidden column lists right in the Web UI. | `config.py`, `server.py`, `static/index.html` |
| **Per-Job AI Token & Cost Visibility + Cached Schemas Manager** | Shows `0 AI calls (free)` or exact AI call/token counts per job in both Results and Recent Scrapes, and surfaces `/api/schemas` in Settings so users can inspect or forget cached schemas without CLI commands. | `llm.py`, `db.py`, `pipeline.py`, `static/index.html` |
| **Tighter HTML Trimming (`htmltrim.py`)** | Drops `<canvas>`/`<audio>`/`<video>`/`<source>`/`<track>`, strips base64 `data:` and `javascript:` URIs, and removes empty attributes before sending HTML to the AI. | `htmltrim.py` |
| **CLI Polish & Shell Alias** | Added `intelligentWebScraper` alias alongside `intelligent-web-scraper`, bare `--port`/`--no-browser` forwarding to `serve`, and clearer `-h`/`--help` with usage examples. | `pyproject.toml`, `cli.py` |

---

## 2. Prioritized Next-Phase UX & Scraping Proposals

1. **Export Filtered Table View Directly (`Export Visible Rows`)**
   - *Idea:* Currently CSV/XLSX/JSON exports download the full SQLite job rows even when the user typed a live search query in `Filter rows…`. Add an **Export filtered** toggle/button so users can export only the rows currently matching their search filter.
2. **Column Visibility & Quick Reorder in Results Table**
   - *Idea:* Add a small **Columns** dropdown above the results table to toggle noisy columns on/off visually and copy individual cells or row JSON in one click.
3. **Incremental "New Since Last Scrape" Diff View**
   - *Idea:* Compare a newly finished job against the previous completed job for the same URL (by `url` / `row_key`) and add a **New / Changed only** filter pill (ideal for daily job or price-drop monitoring).
4. **Live Schema Preview & Selector Tester**
   - *Idea:* Inside the Cached Schemas drawer, let power users inspect a site's saved CSS selectors and edit a single broken selector directly without paying for a full schema regeneration call.
5. **CLI `--preset <name>` Flag for `scrape`**
   - *Idea:* Allow `intelligent-web-scraper scrape --preset "Polish Jobs"` so presets saved in the Web UI can also be invoked in cron jobs or scripts in one line.
6. **Batch URL Queue (Paste Multiple URLs)**
   - *Idea:* Allow pasting multiple newline-separated URLs in the Web UI (or `--urls-file` in CLI) to scrape several categories/pages into one combined, deduplicated table.
