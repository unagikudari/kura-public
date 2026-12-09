"""/status on the dashboards' build (#94 step 5): the nav strip, intake tiles (the image total marked 約 when it is the
planner's estimate), and the extensions' counts as one sortable DataTable. Fake API only."""
import importlib.util
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)

STATUS = dict(totalPosts=1592329, totalEstimated=True, uploads1h=814, uploads24h=14947, poolCount=8116, newPools24h=57,
              latestPost=dict(id=1838404, created="2026-12-05T10:24:40Z", source="https://example.invalid/a/very/long/source/" + "x" * 120),
              extensions=[dict(title="Exta Tasks", extension="exta",
                               stats=[dict(label="open", value=207), dict(label="claimed", value=49, color="#d29922"),
                                      dict(label="done", value=43576, color="#2ea043"), dict(label="error", value=1880, color="#da3633")])])
original = fixture.response


def response(url):
    u = urlparse(url)
    if u.path == "/api/pipeline/status":
        return STATUS
    if u.path == "/api/dashboards/summary":
        return dict(cards={"status": dict(state="ok", line="取り込み 814 / 1 時間", alarms=[], ms=1)})
    return original(url)


fixture.response = response
fixture.f.response = response
fixture.f.f.response = response


def exercise(context, base, width, phone, evidence):
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/status", wait_until="networkidle")
    page.wait_for_selector("[data-status-tiles]")
    tiles = page.locator("[data-status-tiles]").inner_text()
    assert "約 1,592,329" in tiles and "814" in tiles and "#1838404" in tiles, tiles
    rows = page.locator("table tbody tr")
    assert rows.count() == 4, rows.count()
    page.get_by_role("button", name="件数").first.click()            # sort by the count
    first = page.locator("table tbody tr").first.inner_text()
    assert ("49" in first) or ("43,576" in first), first
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "no sideways scroll"
    if evidence:
        page.screenshot(path=str(evidence / f"status-{width}.png"))
    assert not errors, errors
    page.close()
    if evidence and width == 1280:
        wide = context.new_page()
        wide.set_viewport_size({"width": 3440, "height": 1000})
        wide.goto(base + "/status", wait_until="networkidle")
        wide.wait_for_selector("[data-status-tiles]")
        wide.screenshot(path=str(evidence / "status-3440.png"))
        wide.close()
    return {"width": width}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
