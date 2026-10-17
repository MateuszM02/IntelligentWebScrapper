"""Look-alikes of bulldogjob.pl: a Next.js job list (records embedded as __NEXT_DATA__, offers as
<a class="JobListItem_item__..."> cards, a cookie banner) whose "Pokaż więcej ofert" control can work
in several different ways. The real site could not be reached from the development machine, so each
way that control may plausibly work is reproduced here and must be handled:

  bdlink        a plain <a href=".../s/page,2"> in the HTML, no script at all (what a crawler may be served)
  bdclientlink  the same link, but only added by script after the page has loaded; the pages behind it
                don't repeat it, they just carry the page number in their address
  bdbutton      a <button> that reacts to pointerdown + pointerup only (not to `click`)
  bdconsent     a <button> that stays dead until the cookie banner has been answered
  bdrouter      a link handled by script (preventDefault), loading the next batch from a JSON API into a
                NEW container (the list the script watches does not grow)
  bdinert       a control that does nothing whatever you do
  bdblocked     like bdlink, but pages 2+ answer 403 to anything that is not a real browser

Every page holds 12 offers, there are 4 pages (48 offers), and the server ignores ?page=N like the real one.
"""
from __future__ import annotations

import json
import re

PER, PAGES = 12, 4
TOTAL = PER * PAGES
VARIANTS = ("bdlink", "bdclientlink", "bdbutton", "bdconsent", "bdrouter", "bdinert", "bdblocked")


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


def _control_and_script(variant: str, page: int) -> tuple[str, str]:
    nxt = url(variant, page + 1) if page < PAGES else None
    if variant in ("bdlink", "bdblocked"):
        return (f'<a class="more" href="{nxt}">Pokaż więcej ofert</a>' if nxt else ""), ""
    if variant == "bdclientlink":
        script = (
            "<script>setTimeout(function(){var a=document.createElement('a');a.className='more';"
            f"a.href='{nxt}';a.textContent='Pokaż więcej ofert';document.body.appendChild(a);}},300);</script>"
        ) if (nxt and page == 1) else ""          # pages 2+ do not repeat it: only their address shows the pattern
        return "", script
    if variant == "bdinert":
        return '<button class="more">Pokaż więcej ofert</button>', ""
    if variant in ("bdbutton", "bdconsent"):
        everything = json.dumps([job(n) for n in range(1, TOTAL + 1)])
        reveal = (
            f"var all={everything},shown={PER};{CARD_JS}"
            "function more(){var h='';for(var i=shown;i<Math.min(shown+" + str(PER) + ",all.length);i++)h+=card(all[i]);"
            "document.getElementById('list').insertAdjacentHTML('beforeend',h);shown+=" + str(PER) + ";"
            "if(shown>=all.length)document.getElementById('more').style.display='none';}"
            "var b=document.getElementById('more');"
        )
        if variant == "bdbutton":
            # reacts to pointer events only: a bare element.click() does nothing
            wire = "var armed=false;b.addEventListener('pointerdown',function(){armed=true;});" \
                   "b.addEventListener('pointerup',function(){if(armed){armed=false;more();}});"
        else:
            wire = ("document.getElementById('cc-accept').addEventListener('click',function(){"
                    "document.getElementById('cookie-consent').remove();b.addEventListener('click',more);});")
        return '<button id="more" class="more">Pokaż więcej ofert</button>', f"<script>{reveal}{wire}</script>"
    if variant == "bdrouter":
        script = (
            f"<script>{CARD_JS}var next=2,a=document.getElementById('more');"
            "a.addEventListener('click',function(e){e.preventDefault();var p=next;"
            "fetch('/api/bdrouter?page='+p).then(function(r){return r.json();}).then(function(d){"
            "var div=document.createElement('div');div.className='chunk';div.innerHTML=d.jobs.map(card).join('');"
            "document.getElementById('list').after(div);next=p+1;"
            f"if(next>{PAGES})a.style.display='none';else a.href='/bdrouter/s/page,'+next;}});}});</script>"
        )
        return f'<a id="more" class="more" href="{nxt}">Pokaż więcej ofert</a>' if nxt else "", script
    raise ValueError(variant)


def page_html(variant: str, page: int) -> str:
    first = (page - 1) * PER
    jobs = [job(n) for n in range(first + 1, first + PER + 1)]
    data = {"props": {"pageProps": {"jobs": jobs, "page": page}}, "page": "/", "buildId": "abc123"}
    control, script = _control_and_script(variant, page)
    next_data = json.dumps(data).replace("</", "<\\/")
    return (
        f"<html><head><title>Oferty pracy IT</title></head><body>{BANNER}{NAV}"
        f'<main><div id="list">{"".join(card(j) for j in jobs)}</div>{control}</main>{FOOTER}'
        f'<script id="__NEXT_DATA__" type="application/json">{next_data}</script>'
        # accepting the cookies just closes the banner (bdconsent additionally wires its button, see above)
        + ("" if variant == "bdconsent" else
           "<script>document.getElementById('cc-accept').addEventListener('click',function(){"
           "document.getElementById('cookie-consent').remove();});</script>")
        + script + "</body></html>"
    )


def route(path: str, query: dict[str, list[str]], headers: dict[str, str] | None = None) -> tuple | None:
    """(body, content type[, status]) for the replica sites, or None when `path` is not one of them."""
    m = re.match(r"^/api/(bdrouter)$", path)
    if m:
        p = int(query.get("page", ["1"])[0])
        jobs = [job(n) for n in range((p - 1) * PER + 1, p * PER + 1)]
        return json.dumps({"jobs": jobs}), "application/json"
    m = re.match(r"^/(bd\w+)(?:/s/page,(\d+))?$", path)
    if m and m.group(1) in VARIANTS:
        page = int(m.group(2) or 1)
        if not 1 <= page <= PAGES:
            return None                       # past the last page: 404, like a real site
        if m.group(1) == "bdblocked" and page >= 2 and "image/avif" not in (headers or {}).get("Accept", ""):
            return "Forbidden", "text/plain", 403       # real browsers advertise image/avif; scripts rarely do
        return page_html(m.group(1), page), "text/html; charset=utf-8"
    return None
