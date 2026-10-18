# IntelligentWebScraper: working rules

IntelligentWebScraper (a desktop Python tool) by MateuszM02.

## Git

- **Push without asking**, but only after the change is verified: the tests pass and the change itself
  was checked working (e.g. a real run of the CLI / app, not just the unit tests). Say what was verified.
- **Commit as the owner**: `MateuszM02 <96058912+MateuszM02@users.noreply.github.com>`. Do not rewrite commits to another
  author, even if a hook suggests it.
- One logical change per commit; the message says what changed and why.

## IntelligentWebScraper

- **Every commit that touches the app (anything outside `.github/` and this file) bumps its version** in `src/intelligent_web_scraper/__init__.py`
  (the only place it lives; `pyproject.toml` reads it from there): `0.9.0` -> `0.10.0`.
  The installers rebuild only when the version changed, and `intelligent-web-scraper` warns users whose copy is
  older than the folder or GitHub, so a commit without a bump can leave people on stale code.
- Tests: `uv venv && uv pip install -e ".[dev]" && pytest` (parallel, about 30 s; `pytest -n 0 tests/x.py::test_y`
  for one test). Browser tests need Chromium, started once per worker and shared (see `conftest.py`)
  (`intelligent-web-scraper setup`); set `INTELLIGENT_WEB_SCRAPER_REQUIRE_BROWSER=1` so they fail instead of being skipped.
- Test sites live in `tests/conftest.py` and `tests/fake_show_more_sites.py` (replicas of real sites'
  "show more" / pager behaviour). Reproduce a reported site problem there first, then fix it.
