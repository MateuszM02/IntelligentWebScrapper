"""Fake job-board sites for the tests, modelled on bulldogjob.pl: a Next.js job list (records embedded as __NEXT_DATA__, offers as
<a class="JobListItem_item__..."> cards, a cookie banner) whose "Pokaż więcej ofert" control can work
in several different ways. The real site could not be reached from the development machine, so each
way that control may plausibly work is reproduced here and must be handled:

  more-link        a plain <a href=".../s/page,2"> in the HTML, no script at all (what a crawler may be served)
  more-link-added-by-script  the same link, but only added by script after the page has loaded; the pages behind it
                don't repeat it, they just carry the page number in their address
  more-button-pointer-only      a <button> that reacts to pointerdown + pointerup only (not to `click`)
  more-button-after-cookies     a <button> that stays dead until the cookie banner has been answered
  more-link-loads-json      a link handled by script (preventDefault), loading the next batch from a JSON API into a
                NEW container (the list the script watches does not grow)
  more-button-dead       a control that does nothing whatever you do
  more-link-http-blocked     like more-link, but pages 2+ answer 403 to anything that is not a real browser

Every page holds 12 offers, there are 4 pages (48 offers), and the server ignores ?page=N like the real one.

The real site then switches mechanism (seen on bulldogjob.pl: the crawl stopped after page 2 of 10):
page 1 has the "show more" link, page 2 onwards only a numbered pager of BUTTONS (no next link). These
have 6 pages (72 offers):

  more-then-pager      the address of each page (/s/page,N) works, so counting the number up reaches them all
  more-then-script-pager    the server ignores N (any /s/page,N shows page 2); only the button pager works: it loads
                each page from a JSON API, in the browser

What bulldogjob.pl's records really look like (4 pages of 12): GraphQL nodes with "__typename", the company nested, an "id"
that is the offer's whole address segment ("258861-senior-test-automation-engineer-pwc") and no link at all; only the
cards link to /companies/jobs/<id>. "Pokaż więcej ofert" is a button that loads each next batch as GraphQL JSON:

  more-button-graphql   records without links: each one's address is learned from the cards (/companies/jobs/{id})
"""
from __future__ import annotations

import json
import re

PER, PAGES = 12, 4
TOTAL = PER * PAGES
VARIANTS = ("more-link", "more-link-added-by-script", "more-button-pointer-only", "more-button-after-cookies", "more-link-loads-json", "more-button-dead", "more-link-http-blocked")
SWITCH = ("more-then-pager", "more-then-script-pager")
SWITCH_PAGES = 6
GRAPHQL = "more-button-graphql"


def pages_of(variant: str) -> int:
    return SWITCH_PAGES if variant in SWITCH else PAGES


def jobs_on(page: int) -> list[dict]:
    return [job(n) for n in range((page - 1) * PER + 1, page * PER + 1)]


def job(n: int) -> dict:
    return {
        "id": 9000 + n,
        "slug": f"senior-murex-specialist-{n}",
        "title": f"Senior Murex Specialist {n}",
        "company": f"Company {n}",
        "location": "Remote",
        "salary": f"{10000 + n * 100} PLN",
        "contract": "B2B",
    }


def graphql_job(n: int) -> dict:
    """A record the way bulldogjob.pl embeds it: no link, the address segment is its "id"."""
    return {
        "__typename": "Job",
        "id": f"{9000 + n}-senior-murex-specialist-{n}",
        "position": f"Senior Murex Specialist {n}",
        "company": {"__typename": "Company", "name": f"Company {n}"},
        "city": None,
        "remote": True,
        "technologyTags": ["Murex", "SQL"],
    }


def graphql_jobs_on(page: int) -> list[dict]:
    return [graphql_job(n) for n in range((page - 1) * PER + 1, page * PER + 1)]


def graphql_card(j: dict) -> str:
    return (
        f'<a class="JobListItem_item__fYh8y" href="/companies/jobs/{j["id"]}">'
        f'<h3>{j["position"]}</h3><span>{j["company"]["name"]}</span><span>Remote</span></a>'
    )


GRAPHQL_CARD_JS = (
    "function card(j){return '<a class=\"JobListItem_item__fYh8y\" href=\"/companies/jobs/'+j.id+'\">'"
    "+'<h3>'+j.position+'</h3><span>'+j.company.name+'</span><span>Remote</span></a>';}"
)


def card(j: dict) -> str:
    return (
        f'<a class="JobListItem_item__fYh8y" href="/companies/jobs/{j["id"]}-{j["slug"]}">'
        f'<h3>{j["title"]}</h3><span>{j["company"]}</span><span>{j["location"]}</span>'
        f'<span>{j["salary"]}</span><span>{j["contract"]}</span></a>'
    )


def url(variant: str, page: int) -> str:
    return f"/{variant}" if page == 1 else f"/{variant}/s/page,{page}"


BANNER = """<div id="cookie-consent" style="position:fixed;bottom:0;left:0;right:0;background:#222;color:#fff;padding:14px;z-index:99999">
Korzystamy z plików cookies. Więcej w <a href="/polityka">polityce prywatności</a>.
<button id="cc-settings">Zmień ustawienia</button> <button id="cc-accept">Akceptuj wszystkie cookies</button></div>"""

NAV = ('<nav><a href="/oferty">Oferty pracy</a> <a href="/pracodawcy">Pracodawcy IT</a> <a href="/blog">Blog</a>'
       ' <button>Filtruj</button></nav>')
FOOTER = '<footer><a href="/polityka">Polityka prywatności</a> <a href="/regulamin">Regulamin</a> <a href="/kontakt">Kontakt</a></footer>'

CARD_JS = (
    "function card(j){return '<a class=\"JobListItem_item__fYh8y\" href=\"/companies/jobs/'+j.id+'-'+j.slug+'\">'"
    "+'<h3>'+j.title+'</h3><span>'+j.company+'</span><span>'+j.location+'</span><span>'+j.salary+'</span><span>'+j.contract+'</span></a>';}"
)


def _button_pager(variant: str, page: int) -> tuple[str, str]:
    """1 2 3 … as <button>s with no address, like a Material-UI pager; the script loads the page."""
    total = pages_of(variant)
    parts = []
    for i in range(1, total + 1):
        cur = ' aria-current="true"' if i == page else ""
        parts.append(f'<li><button data-p="{i}" aria-label="Go to page {i}"{cur}>{i}</button></li>')
    nums = "".join(parts)
    html = (f'<nav aria-label="pagination"><ul id="pager"><li><button class="prev" aria-label="Go to previous page">‹</button></li>'
            f'{nums}<li><button class="next" aria-label="Go to next page">›</button></li></ul></nav>')
    script = (
        f"<script>{CARD_JS}var page={page},total={total};"
        "function mark(){document.querySelectorAll('#pager [data-p]').forEach(function(b){"
        "if(+b.dataset.p===page)b.setAttribute('aria-current','true');else b.removeAttribute('aria-current');});"
        "var n=document.querySelector('#pager .next');if(page>=total){n.setAttribute('aria-disabled','true');n.disabled=true;}}"
        "function go(p){if(p<1||p>total)return;"
        f"fetch('/api/{variant}?page='+p).then(function(r){{return r.json();}}).then(function(d){{"
        "page=p;document.getElementById('list').innerHTML=d.jobs.map(card).join('');mark();});}"
        "document.getElementById('pager').addEventListener('click',function(e){var b=e.target.closest('button');if(!b)return;"
        "if(b.dataset.p)go(+b.dataset.p);else if(b.classList.contains('next'))go(page+1);else go(page-1);});mark();</script>"
    )
    return html, script


def _control_and_script(variant: str, page: int) -> tuple[str, str]:
    nxt = url(variant, page + 1) if page < pages_of(variant) else None
    if variant in SWITCH:
        if page == 1:
            return f'<a class="more" href="{nxt}">Pokaż więcej ofert</a>', ""
        return _button_pager(variant, page)
    if variant in ("more-link", "more-link-http-blocked"):
        return (f'<a class="more" href="{nxt}">Pokaż więcej ofert</a>' if nxt else ""), ""
    if variant == "more-link-added-by-script":
        script = (
            "<script>setTimeout(function(){var a=document.createElement('a');a.className='more';"
            f"a.href='{nxt}';a.textContent='Pokaż więcej ofert';document.body.appendChild(a);}},300);</script>"
        ) if (nxt and page == 1) else ""          # pages 2+ do not repeat it: only their address shows the pattern
        return "", script
    if variant == "more-button-dead":
        return '<button class="more">Pokaż więcej ofert</button>', ""
    if variant in ("more-button-pointer-only", "more-button-after-cookies"):
        everything = json.dumps([job(n) for n in range(1, TOTAL + 1)])
        reveal = (
            f"var all={everything},shown={PER};{CARD_JS}"
            "function more(){var h='';for(var i=shown;i<Math.min(shown+" + str(PER) + ",all.length);i++)h+=card(all[i]);"
            "document.getElementById('list').insertAdjacentHTML('beforeend',h);shown+=" + str(PER) + ";"
            "if(shown>=all.length)document.getElementById('more').style.display='none';}"
            "var b=document.getElementById('more');"
        )
        if variant == "more-button-pointer-only":
            # reacts to pointer events only: a bare element.click() does nothing
            wire = "var armed=false;b.addEventListener('pointerdown',function(){armed=true;});" \
                   "b.addEventListener('pointerup',function(){if(armed){armed=false;more();}});"
        else:
            wire = ("document.getElementById('cc-accept').addEventListener('click',function(){"
                    "document.getElementById('cookie-consent').remove();b.addEventListener('click',more);});")
        return '<button id="more" class="more">Pokaż więcej ofert</button>', f"<script>{reveal}{wire}</script>"
    if variant == GRAPHQL:
        script = (
            f"<script>{GRAPHQL_CARD_JS}var next=2,b=document.getElementById('more');"
            "b.addEventListener('click',function(){var p=next;"
            f"fetch('/api/{GRAPHQL}?page='+p).then(function(r){{return r.json();}}).then(function(d){{"
            "document.getElementById('list').insertAdjacentHTML('beforeend',d.data.searchJobs.nodes.map(card).join(''));"
            f"next=p+1;if(next>{PAGES})b.style.display='none';}});}});</script>"
        )
        return '<button id="more" class="more">Pokaż więcej ofert</button>', script
    if variant == "more-link-loads-json":
        script = (
            f"<script>{CARD_JS}var next=2,a=document.getElementById('more');"
            "a.addEventListener('click',function(e){e.preventDefault();var p=next;"
            "fetch('/api/more-link-loads-json?page='+p).then(function(r){return r.json();}).then(function(d){"
            "var div=document.createElement('div');div.className='chunk';div.innerHTML=d.jobs.map(card).join('');"
            "document.getElementById('list').after(div);next=p+1;"
            f"if(next>{PAGES})a.style.display='none';else a.href='/more-link-loads-json/s/page,'+next;}});}});</script>"
        )
        return f'<a id="more" class="more" href="{nxt}">Pokaż więcej ofert</a>' if nxt else "", script
    raise ValueError(variant)


def page_html(variant: str, page: int) -> str:
    jobs = graphql_jobs_on(page) if variant == GRAPHQL else jobs_on(page)
    draw = graphql_card if variant == GRAPHQL else card
    data = {"props": {"pageProps": {"jobs": jobs, "page": page}}, "page": "/", "buildId": "abc123"}
    control, script = _control_and_script(variant, page)
    next_data = json.dumps(data).replace("</", "<\\/")
    return (
        f"<html><head><title>Oferty pracy IT</title></head><body>{BANNER}{NAV}"
        f'<main><div id="list">{"".join(draw(j) for j in jobs)}</div>{control}</main>{FOOTER}'
        f'<script id="__NEXT_DATA__" type="application/json">{next_data}</script>'
        # accepting the cookies just closes the banner (more-button-after-cookies additionally wires its button, see above)
        + ("" if variant == "more-button-after-cookies" else
           "<script>document.getElementById('cc-accept').addEventListener('click',function(){"
           "document.getElementById('cookie-consent').remove();});</script>")
        + script + "</body></html>"
    )


def route(path: str, query: dict[str, list[str]], headers: dict[str, str] | None = None) -> tuple | None:
    """(body, content type[, status]) for the replica sites, or None when `path` is not one of them."""
    if path == f"/api/{GRAPHQL}":
        nodes = graphql_jobs_on(int(query.get("page", ["1"])[0]))
        return json.dumps({"data": {"searchJobs": {"__typename": "JobsConnection", "nodes": nodes}}}), "application/json"
    m = re.match(r"^/api/(more-link-loads-json|more-then-script-pager)$", path)
    if m:
        return json.dumps({"jobs": jobs_on(int(query.get("page", ["1"])[0]))}), "application/json"
    m = re.match(r"^/([a-z-]+)(?:/s/page,(\d+))?$", path)
    if m and m.group(1) in VARIANTS + SWITCH + (GRAPHQL,):
        page = int(m.group(2) or 1)
        if not 1 <= page <= pages_of(m.group(1)):
            return None                       # past the last page: 404, like a real site
        if m.group(1) == "more-then-script-pager":
            page = min(page, 2)               # this server ignores the number in the address
        if m.group(1) == "more-link-http-blocked" and page >= 2 and "image/avif" not in (headers or {}).get("Accept", ""):
            return "Forbidden", "text/plain", 403       # real browsers advertise image/avif; scripts rarely do
        return page_html(m.group(1), page), "text/html; charset=utf-8"
    return None
