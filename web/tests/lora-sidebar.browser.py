"""/lora's sidebar filters the whole page and lives in the URL; the list is a sortable, filterable table
(owner 2026-12-03: 「サイドバーのボタン機能している？常に右に見えるのは 系列 と 要対応」 — the buttons filtered only
the card list 4600px below and left the URL alone; every dashboard: a table with sorting and filters, full width).
Fake API only, no writes."""
import importlib.util
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
state = HERE.parents[1] / ".kura-extensions.json"
installed = {entry["id"] for entry in json.loads(state.read_text())["extensions"]} if state.exists() else set()


def lora(i, name, base, kind, status, posts):
    return dict(id=i, name=name, base_model=base, kind=kind, status=status, asset_status=None, origin="trained",
                post_count=posts, sources=[], concepts=[], warnings=[], size_bytes=100_000_000 + i,
                created_at=f"2026-12-0{i}T00:00:00Z", created_by="t", sha256=None, canonical_path=None, notes=None)


LORAS = [lora(1, "sx-chara-v1", "sdxl", "character", "available", 40), lora(2, "sx-style-v1", "illustrious", "style", "available", 90),
         lora(3, "an-concept-v1", "anima", "concept", "available", 10), lora(4, "an-concept-v2", "anima", "concept", "training", 70),
         lora(5, "an-style-v1", "anima", "style", "failed", 25), lora(6, "detector", "yolo", None, "available", 0)]


def version(l, state):
    # series versions carry their asset's row fields (kura-lora docs/lora-list-data.md 1b)
    return dict(id=l["id"], name=l["name"], label=l["name"].rsplit("-", 1)[-1], state=state, in_use=[], pools=[], teachers=None,
                teacher_pools=None, owner=None, run=None, thumb=None, base_model=l["base_model"], kind=l["kind"],
                asset_status=l["status"], removed=None, thumbnail_post_id=None, library_thumbnail_url=None)


def family_of(l):
    v = (l["base_model"] or "").lower()
    for key, words in (("sdxl", ("sdxl", "illustrious", "noob", "pony")), ("anima", ("anima",)), ("sd15", ("sd1.5", "sd15")),
                       ("krea", ("krea",))):
        if any(w in v for w in words):
            return key
    return "other"


def category_of(l):
    return "chara" if l["kind"] == "character" else l["kind"]


SORT = {"name": lambda l: l["name"], "posts": lambda l: l["post_count"], "size": lambda l: l["size_bytes"],
        "created": lambda l: l["created_at"], "status": lambda l: l["status"], "kind": lambda l: l["kind"] or "",
        "family": family_of, "origin": lambda l: l["origin"]}


def list_shape(query):
    """The server side of GET /api/loras (kura-lora 0.47.0): filter, search, sort, page; facets over the unfiltered set."""
    q = {k: v[0] for k, v in parse_qs(query).items()}
    rows = [l for l in LORAS if (q.get("family") in (None, family_of(l))) and (q.get("category") in (None, category_of(l)))
            and (q.get("status") in (None, l["status"])) and q.get("q", "").lower() in l["name"].lower()]
    rows.sort(key=lambda l: (SORT[q.get("sort", "created")](l), l["id"]), reverse=q.get("desc", "1") == "1")
    off, lim = int(q.get("offset", 0)), int(q.get("limit", 100))
    facets = {"family": {}, "family_category": {}, "status": {}, "removed": 0}
    for l in LORAS:
        f, c = family_of(l), category_of(l)
        facets["family"][f] = facets["family"].get(f, 0) + 1
        facets["family_category"].setdefault(f, {})
        if c:
            facets["family_category"][f][c] = facets["family_category"][f].get(c, 0) + 1
        facets["status"][l["status"]] = facets["status"].get(l["status"], 0) + 1
    return dict(loras=[dict(l, label=l["name"], training=None, removed=None) for l in rows[off:off + lim]], total=len(rows),
                facets=facets, server_now="2026-12-03T12:00:00Z")


SERIES = [dict(family="sx-chara", versions=[version(LORAS[0], "in_use")], in_use=["v1"], compare=False),
          dict(family="an-concept", versions=[version(LORAS[2], "superseded"), version(LORAS[3], "training")], in_use=[], compare=True)]
original = fixture.response


def response(url):
    parsed = urlparse(url)
    path = parsed.path
    if path == "/api/loras":
        return list_shape(parsed.query)
    if path.startswith("/api/loras/") and path.rsplit("/", 1)[-1].isdigit():
        return next(l for l in LORAS if l["id"] == int(path.rsplit("/", 1)[-1]))     # the detail of an opened row
    if path == "/api/lora-runs":
        return dict(runs=[], server_now="2026-12-03T12:00:00Z")
    if path == "/api/lora/series":
        return dict(series=SERIES)
    return original(url)


fixture.response = response
fixture.f.response = response
fixture.f.f.response = response

ROWS = "() => [...document.querySelectorAll('.table-wrap table tbody tr:not(.dt-after) .rowname')].map(b => b.textContent.replace(/^[▸▾]\\s*/, '').trim())"
SERIES_SHOWN = "() => [...document.querySelectorAll('.series .sname')].map(e => e.textContent.trim())"
TABLE_IN_VIEW = "() => { const r = document.querySelector('.table-wrap table').getBoundingClientRect(); return r.top < innerHeight; }"


def rows_become(page, expected, ordered=True):
    """Every choice is a navigation now (the server filters and sorts), so wait for the rows to arrive."""
    js = f"() => {{ const r = ({ROWS})(); const e = {json.dumps(expected)}; return JSON.stringify({'r' if ordered else 'r.slice().sort()'}) === JSON.stringify({'e' if ordered else 'e.slice().sort()'}); }}"
    try:
        page.wait_for_function(js, timeout=5000)
    except Exception:
        raise AssertionError(f"rows {page.evaluate(ROWS)} != {expected}")


def exercise(context, base, width, phone, evidence):
    if "lora" not in installed:
        return {"width": width, "skipped": "lora not installed"}
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base + "/lora", wait_until="networkidle")
    assert sorted(page.evaluate(ROWS)) == sorted(l["name"] for l in LORAS)
    seen = {"all": len(page.evaluate(ROWS))}
    if not phone:
        assert page.evaluate(TABLE_IN_VIEW), "the table must start on the first screen"
        nav = page.locator("aside.library-nav")
        nav.get_by_role("button", name="Anima").first.click()
        page.wait_for_function("() => new URL(location.href).searchParams.get('family') === 'anima'")
        rows_become(page, ["an-concept-v1", "an-concept-v2", "an-style-v1"], ordered=False)
        assert page.evaluate(SERIES_SHOWN) == ["an-concept"], page.evaluate(SERIES_SHOWN)
        assert "Anima" in page.locator("h1").inner_text()
        if evidence:
            page.screenshot(path=str(evidence / f"lora-sidebar-anima-{width}.png"))
        # a category under SDXL: both go into the URL; series without such a version disappear
        nav.locator(".nav-categories").first.get_by_role("button", name="キャラクター").click()
        page.wait_for_function("() => new URL(location.href).searchParams.get('category') === 'chara'")
        assert parse_qs(urlparse(page.url).query) == {"family": ["sdxl"], "category": ["chara"]}
        rows_become(page, ["sx-chara-v1"])
        assert page.evaluate(SERIES_SHOWN) == ["sx-chara"]
        page.go_back()
        page.wait_for_function("() => new URL(location.href).searchParams.get('family') === 'anima' && !new URL(location.href).searchParams.has('category')")
        rows_become(page, ["an-concept-v1", "an-concept-v2", "an-style-v1"], ordered=False)
        page.reload(wait_until="networkidle")
        assert len(page.evaluate(ROWS)) == 3, "the choice survives a reload"
        # sorting: 教師 descending, then ascending
        page.locator("th", has_text="教師").get_by_role("button").click()
        page.wait_for_function("() => document.querySelector('th[aria-sort=descending]')?.textContent.includes('教師')")
        rows_become(page, ["an-concept-v2", "an-style-v1", "an-concept-v1"])
        page.locator("th", has_text="教師").get_by_role("button").click()
        rows_become(page, ["an-concept-v1", "an-style-v1", "an-concept-v2"])
        # status filter from the legend, with its label
        page.locator(".dt-legend button", has_text="失敗").click()
        rows_become(page, ["an-style-v1"])
        page.locator(".dt-legend button", has_text="失敗").click()
        rows_become(page, ["an-concept-v1", "an-style-v1", "an-concept-v2"])
        # a row opens its details (fetched from GET /api/loras/{id})
        page.locator(".rowname", has_text="an-concept-v2").click()
        page.wait_for_selector("tr.dt-after .card")
        assert page.locator("tr.dt-after .card").count() == 1
        # taking a LoRA out of use asks the kind and the reason, and sends who (kura 0237, #196)
        sent = []
        context.route("**/m/loras/*/retire", lambda route: (sent.append(json.loads(route.request.post_data or "{}")),
                                                            route.fulfill(json={"ok": True}))[-1])
        page.locator(".rowname", has_text="an-concept-v1").click()            # an available LoRA (a training one has no ごみ箱)
        card = page.locator("tr.dt-after .card", has_text="an-concept-v1")
        card.locator("button", has_text="ごみ箱").click()
        form = page.locator("[data-lora-retire-form]")
        assert form.locator("button[type=submit]").is_disabled(), "no reason, no retire"
        form.locator("select").select_option("superseded")
        form.locator("input").fill("v3 に置き換え (test)")
        form.locator("button[type=submit]").click()
        page.wait_for_function("() => !document.querySelector('[data-lora-retire-form]')")
        assert len(sent) == 1 and sent[0]["source"] == "superseded" and sent[0]["reason"] == "v3 に置き換え (test)"
        assert sent[0]["by"].endswith("(/lora)"), sent[0]
        page.locator(".rowname", has_text="an-concept-v1").click()            # close it again
        nav.get_by_role("button", name="すべて").first.click()
        page.wait_for_function("() => !['family', 'category'].some(k => new URL(location.href).searchParams.has(k))")
        seen["anima"] = 3
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if evidence:
        page.screenshot(path=str(evidence / f"lora-sidebar-{width}.png"))
    assert not errors, errors
    page.close()
    return {"width": width, "rows": seen}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
