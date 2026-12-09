"""/dashboards/age: the owner's age-check queue (#194). One at a time with keys 1/2/3 and arrows, a grid where several
get the same answer, reason facets. Fake API only; the owner's answers go to a fake /m/age/answers inside this test
(recorded, never sent anywhere)."""
import importlib.util
import json
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

ROWS = [dict(post_id=100 + i, reasons=[r], question_id=900 + i, asked_at=f"2026-12-05T0{i}:00:00Z", asked_by="worker",
             evidence={"kind": "face"} if r == "age_doubt" else {"tags": ["some_character"]}, note="",
             thumbnail_url=f"/fixture/{100 + i}.svg")
        for i, r in enumerate(["age_doubt", "character_guess", "character_guess", "migrated", "judge_flag"])]
CHARS = [dict(key=k, label=l, state="unrecorded", reason=None, question_id=i, evidence=ev, asked_at="2026-12-05T00:00:00Z",
              asked_by="migration", evidence_minor=bool(ev.get("minor")))
         for i, (k, l, ev) in enumerate([("aira", "Aira", {"minor": True, "reason": "ダンダダン: 高校生"}),
                                         ("momo", "Momo", {"minor": True, "reason": "ダンダダン: 高校生"}),
                                         ("cindy_aurum", "Cindy", {"reason": "FFXV: 成人 (原作設定)"})])]
original = fixture.response
STATE = {"rows": None, "answers": []}


def queue(query):
    q = parse_qs(query)
    rows = STATE["rows"]
    shown = [r for r in rows if "reason" not in q or q["reason"][0] in r["reasons"]]
    facets = {}
    for r in rows:
        for k in r["reasons"]:
            facets[k] = facets.get(k, 0) + 1
    return dict(rows=shown, total=len(shown), facets={"reason": facets}, limit=100, offset=0, can_answer=True)


def response(url):
    u = urlparse(url)
    if u.path == "/api/age/queue":
        return queue(u.query)
    if u.path == "/api/characters":
        rows = STATE["chars"]
        return dict(rows=rows, total=len(rows), facets={"state": {"unrecorded": len(rows)}}, limit=200, offset=0,
                    can_answer=True)
    if u.path == "/api/dashboards/summary":
        return dict(cards={"age": dict(state="warn", line=f"owner の答え待ち {len(STATE['rows'])} 件", alarms=[], ms=1)})
    return original(url)


fixture.response = response
fixture.f.response = response
fixture.f.f.response = response

ONE = "() => document.querySelector('[data-age-one]')?.getAttribute('data-age-one')"


def exercise(context, base, width, phone, evidence):
    STATE["rows"] = [dict(r) for r in ROWS]
    STATE["answers"] = []
    STATE["chars"] = [dict(c) for c in CHARS]
    STATE["char_answers"] = []

    def char_answer(route):
        key = urlparse(route.request.url).path.split("/")[-2]
        STATE["char_answers"].append((key, json.loads(route.request.post_data or "{}")))
        STATE["chars"] = [c for c in STATE["chars"] if c["key"] != key]
        route.fulfill(json=dict(key=key, state="not_minor", reason="", answered_at=None))
    context.route("**/m/characters/*/answers", char_answer)

    def answer(route):
        body = json.loads(route.request.post_data or "{}")
        STATE["answers"].append(body)
        STATE["rows"] = [r for r in STATE["rows"] if r["post_id"] != body["post_id"]]
        route.fulfill(json=dict(post_id=body["post_id"], state=body["answer"], reasons=[], answered_on=body["post_id"],
                                questions=[], answers=[]))
    context.route("**/m/age/answers", answer)            # registered last, so it wins over the harness's write refusal
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/dashboards/age", wait_until="networkidle")
    page.wait_for_selector("[data-age-one]")
    assert page.locator("[data-age-total]").inner_text() == "5 件待ち"
    assert page.evaluate(ONE) == "100"
    # keys: → moves, 1 answers child with the shown question, 2 answers not_child
    page.keyboard.press("ArrowRight")
    assert page.evaluate(ONE) == "101"
    page.keyboard.press("2")
    page.wait_for_function("() => document.querySelector('[data-age-total]')?.textContent === '4 件待ち'")
    assert STATE["answers"][-1] == {"post_id": 101, "answer": "not_child", "question_id": 901}
    assert page.evaluate(ONE) == "102", "the next one comes up"
    page.locator("[data-age-answer=child]").click()
    page.wait_for_function("() => document.querySelector('[data-age-total]')?.textContent === '3 件待ち'")
    assert STATE["answers"][-1]["answer"] == "child"
    if evidence:
        page.screenshot(path=str(evidence / f"age-one-{width}.png"))
    # on a phone the card floats in the middle, the page around it (owner 12-06): a real tap on the surround closes it and
    # the filter is then the element under the finger — reached by input, not by a script
    if page.locator("[data-age-card]").count():
        box = page.locator("[data-age-card]").bounding_box()
        assert box["width"] < width and box["y"] > 0, ("the card floats, not full screen", box)
        page.mouse.click(width / 2, box["y"] / 2)
        page.wait_for_selector("[data-age-card]", state="detached")
        f = page.locator("[data-age-reason=migrated]")
        f.scroll_into_view_if_needed()
        b = f.bounding_box()
        assert page.evaluate("([x, y]) => document.elementFromPoint(x, y)?.closest('[data-age-reason]')?.dataset.ageReason",
                             [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2]) == "migrated", "the filter is not under the finger"
    # the facets filter by reason
    page.locator("[data-age-reason=migrated]").click()
    page.wait_for_function("() => document.querySelector('[data-age-one]')?.getAttribute('data-age-one') === '103'")
    page.get_by_role("button", name="すべて").click()
    page.wait_for_function("() => document.querySelector('[data-age-total]')?.textContent === '3 件待ち'")
    # the grid: pick two, answer them together
    page.get_by_role("button", name="格子").click()
    page.locator("[data-age-cell='100']").click()
    page.locator("[data-age-cell='104']").click()
    page.locator(".bulk button.ans.unknown").click()
    page.wait_for_function("() => document.querySelector('[data-age-total]')?.textContent === '1 件待ち'")
    assert [a["post_id"] for a in STATE["answers"][-2:]] == [100, 104] and STATE["answers"][-1]["answer"] == "unknown"
    if evidence:
        page.screenshot(path=str(evidence / f"age-grid-{width}.png"))
    # characters: canon-minor evidence first; the owner answers with an optional reason
    page.locator("[data-age-view=chars]").click()
    page.wait_for_selector("[data-char]")
    assert page.evaluate("() => [...document.querySelectorAll('[data-char]')].map(e => e.dataset.char)") == ["aira", "momo", "cindy_aurum"]
    page.locator("[data-char=cindy_aurum] input").fill("原作で成人 (test)")
    page.locator("[data-char=cindy_aurum] [data-char-answer=not_minor]").click()
    page.wait_for_function("() => !document.querySelector('[data-char=cindy_aurum]')")
    assert STATE["char_answers"][-1] == ("cindy_aurum", {"verdict": "not_minor", "reason": "原作で成人 (test)", "question_id": 2})
    if evidence:
        page.screenshot(path=str(evidence / f"age-chars-{width}.png"))
    page.locator("[data-age-view=posts]").click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    page.close()
    if evidence and width == 1280:                       # the owner's ultrawide too
        STATE["rows"] = [dict(r) for r in ROWS]
        wide = context.new_page()
        wide.set_viewport_size({"width": 3440, "height": 1300})
        wide.goto(base + "/dashboards/age", wait_until="networkidle")
        wide.wait_for_selector("[data-age-one]")
        wide.screenshot(path=str(evidence / "age-one-3440.png"))
        wide.get_by_role("button", name="格子").click()
        wide.screenshot(path=str(evidence / "age-grid-3440.png"))
        STATE["chars"] = [dict(c) for c in CHARS]
        wide.locator("[data-age-view=chars]").click()
        wide.wait_for_selector("[data-char]")
        wide.screenshot(path=str(evidence / "age-chars-3440.png"))
        wide.close()
    return {"width": width, "answered": len(STATE["answers"])}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
