from __future__ import annotations

from lxml import html as lxml_html

from mm_scraper.pagination import (
    PageStyle,
    Paginator,
    apply_style,
    current_number,
    detect_style,
    explicit_next,
    is_next_label,
)


def doc(html: str):
    return lxml_html.fromstring(html)


def test_next_labels_in_several_languages():
    for label in ("Next", "next page", "Następna", "Następna strona", "Dalej", "Weiter", "Suivant",
                  "›", "»", "→", "Next ›", "Następna »", " NEXT  "):
        assert is_next_label(label), label
    for label in ("Previous", "Poprzednia", "Contact", "Nextcloud", "Pokaż więcej", "", "2"):
        assert not is_next_label(label), label


def test_explicit_next_prefers_rel_and_ignores_disabled_and_other_sites():
    page = doc(
        '<a class="disabled" href="/p/2">Next</a>'
        '<a href="https://ads.example/x">Next</a>'
        '<a aria-label="Go to next page" href="/p/3">&gt;</a>'
    )
    assert explicit_next(page, "http://s.test/p/1", None) == "http://s.test/p/3"
    page = doc('<a href="/other">Next</a><link rel="next" href="/p/9">')
    assert explicit_next(page, "http://s.test/p/8", None) == "http://s.test/p/9"   # rel=next wins
    assert explicit_next(doc('<a href="/p/1">Next</a>'), "http://s.test/p/1", None) is None   # self


def test_detects_query_pattern_from_numbered_links():
    page = doc('<nav><a href="/jobs?pn=1">1</a><a href="/jobs?pn=2">2</a><a href="/jobs?pn=3">3</a></nav>')
    style = detect_style(page, "http://s.test/jobs")
    assert style == PageStyle("query", "pn")
    assert apply_style(style, "http://s.test/jobs", 2) == "http://s.test/jobs?pn=2"
    assert current_number(style, "http://s.test/jobs?pn=7&x=1") == 7
    assert apply_style(style, "http://s.test/jobs?pn=7&x=1", 8) == "http://s.test/jobs?x=1&pn=8"


def test_detects_path_pattern_and_keeps_current_number():
    page = doc('<a href="/jobs/page/1/">1</a><a href="/jobs/page/2/">2</a><a href="/jobs/page/3/">3</a>')
    style = detect_style(page, "http://s.test/jobs/page/2/")
    assert style == PageStyle("path", "/jobs/page/", "/")
    assert current_number(style, "http://s.test/jobs/page/2/") == 2
    assert apply_style(style, "http://s.test/jobs/page/2/", 3) == "http://s.test/jobs/page/3/"
    # from the un-numbered first page
    assert detect_style(page, "http://s.test/jobs") == style


def test_numbered_links_elsewhere_or_unrelated_numbers_are_not_pagination():
    page = doc('<a href="/other?page=2">2</a><a href="/jobs?id=5">2</a><a href="/jobs?pn=2">two</a>')
    assert detect_style(page, "http://s.test/jobs") is None


def test_paginator_order_link_then_numbers_then_guesses():
    p = Paginator(None)
    cands, authoritative = p.candidates('<a rel="next" href="/a?page=2">x</a>', "http://s.test/a")
    assert authoritative and cands[0].url == "http://s.test/a?page=2"

    p = Paginator(None)
    cands, authoritative = p.candidates('<a href="/a?pn=2">2</a>', "http://s.test/a")
    assert authoritative and cands[0].url == "http://s.test/a?pn=2" and cands[0].style.name == "pn"

    p = Paginator(None)
    cands, authoritative = p.candidates("<p>nothing</p>", "http://s.test/a?strona=3")
    assert not authoritative
    assert cands[0].url == "http://s.test/a?strona=4"          # a parameter already in the URL first
    assert {c.style.name for c in cands} == {"page", "pn", "p", "pageNumber", "strona"}

    p.give_up_guessing()
    assert p.candidates("<p>nothing</p>", "http://s.test/a") == ([], True)


def test_learned_style_is_reused_on_later_pages():
    p = Paginator(None)
    cands, _ = p.candidates("<p>nothing</p>", "http://s.test/a")
    guess = next(c for c in cands if c.style.name == "pn")
    p.learn(guess)
    cands, authoritative = p.candidates("<p>nothing</p>", "http://s.test/a?pn=2")
    assert authoritative and cands[0].url == "http://s.test/a?pn=3"


def test_has_load_more_detects_buttons_but_not_navigation_links():
    from mm_scraper.pagination import has_load_more

    assert has_load_more('<button class="x">Pokaż więcej</button>')
    assert has_load_more('<a href="#">Load more results</a>')
    assert has_load_more('<div role="button">Zobacz więcej ofert</div>')
    assert not has_load_more('<a href="/more-jobs">Show more</a>')       # a real link leaves the page
    assert not has_load_more('<button>Apply now</button><p>Show more of our story</p>')
