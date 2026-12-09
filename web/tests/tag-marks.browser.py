"""The image screen's tag list marks each tag with its origin and, when the tagger and people disagreed on it, ⚡N
(#250); the sidebar heading carries only the total, hidden at 0. Fake API only (GET), no writes."""
import importlib.util
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
original = fixture.response

PROVENANCE = dict(post_id=1000,
                  origins={"fixture_artist": dict(origin="source_author", unit="work"),
                           "fixture_character_a": dict(origin="tagger", unit=None),
                           "fixture_character_b": dict(origin="human", unit=None),
                           "fixture_work": dict(origin="unknown", unit=None)},
                  disagreements=dict(available=True, events=3, tags=[
                      dict(tag="fixture_character_a", kind="tagger_added_person_said_no", n=2, releases=[13, 14],
                           last_at="2026-12-05T10:00:00+00:00"),
                      dict(tag="fixture_character_b", kind="tagger_missed_person_added", n=1, releases=[14],
                           last_at="2026-12-04T10:00:00+00:00")]),
                  candidates=[dict(tag="fixture_candidate", score=0.72, release_id=14),
                              dict(tag="fixture_character_b", score=0.4, release_id=14)])   # already a tag: not offered
CLEAN = dict(post_id=1001, origins={}, disagreements=dict(available=True, events=0, tags=[]))


def response(url):
    u = urlparse(url)
    if u.path == "/api/post/1000/tag-provenance":
        return PROVENANCE
    if u.path.endswith("/tag-provenance"):
        return CLEAN
    return original(url)


fixture.response = response
fixture.f.response = response
fixture.f.f.response = response


def exercise(context, base, width, phone, evidence):
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/post/1000?idx=0", wait_until="networkidle")
    fixture.f.f.wait_full_image(page, 1000)
    if not page.locator(".lb-tag-sidebar").count():
        page.keyboard.press("t")
    page.wait_for_selector("[data-tag-marks=fixture_character_a]")
    marks = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('[data-tag-marks]')].map(e =>
        [e.dataset.tagMarks, [e.querySelector('[data-origin]')?.dataset.origin ?? null,
                              e.querySelector('[data-disagreements]')?.dataset.disagreements ?? null]]))""")
    assert marks == {"fixture_artist": ["source", None], "fixture_character_a": ["tagger", "2"],
                     "fixture_character_b": ["human", "1"], "fixture_work": ["unknown", None]}, marks
    assert page.locator("[data-origin=source]").get_attribute("title") == "作品の作者・出典のタグ・作品単位"
    assert page.locator("[data-disagreement-total]").inner_text() == "⚡ タガーと食い違い 計 3 回 (release ごと)"
    page.locator("[data-tag-marks=fixture_character_a] button.dis").click()
    note = page.locator("[data-tag-marks=fixture_character_a] .dis-lines").inner_text()
    assert "タガーが付けたが人は無いと判断 — 2 release (rel13, rel14)" in note, note
    # #403: the tagger's character candidates sit apart from the tags; a press adds one to the tags (save confirms)
    offered = page.locator("[data-tag-candidates] [data-candidate]")
    assert [offered.nth(i).get_attribute("data-candidate") for i in range(offered.count())] == ["fixture_candidate"]
    assert offered.first.inner_text() == "候 fixture_candidate 0.72"
    assert not page.locator("[data-candidates-conflict]").count(), "two candidates, but not a solo picture"
    offered.first.click()
    page.wait_for_selector("[data-tag-candidates]", state="detached")
    assert page.locator(".lb-tag-scroll").inner_text().count("fixture_candidate") == 1
    if evidence:
        page.screenshot(path=str(evidence / f"tag-marks-{width}.png"))
    page.goto(base + "/post/1001?idx=1", wait_until="networkidle")
    fixture.f.f.wait_full_image(page, 1001)
    page.wait_for_timeout(300)
    assert not page.locator("[data-disagreement-total]").count(), "no badge at 0"
    assert not errors, errors
    page.close()
    if evidence and width == 1280:                       # the owner's ultrawide
        wide = context.new_page()
        wide.set_viewport_size({"width": 3440, "height": 1300})
        wide.goto(base + "/post/1000?idx=0", wait_until="networkidle")
        fixture.f.f.wait_full_image(wide, 1000)
        if not wide.locator(".lb-tag-sidebar").count():
            wide.keyboard.press("t")
        wide.wait_for_selector("[data-tag-marks=fixture_character_a]")
        wide.screenshot(path=str(evidence / "tag-marks-3440.png"))
        wide.close()
    return {"width": width}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
