"""Verify that a built Web header has the one dashboards entry and that its index lists the composed extensions."""
import importlib.util
import json
from pathlib import Path

from playwright.sync_api import expect


HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
state = HERE.parents[1] / ".kura-extensions.json"
installed = {entry["id"] for entry in json.loads(state.read_text())["extensions"]} if state.exists() else set()


def exercise(context, base, width, phone, evidence):
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    console_errors = []
    page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)
    page.route("**/m/client-timing", lambda route: route.fulfill(status=204))
    page.goto(base + "/?q=", wait_until="networkidle")
    nav = page.locator("nav.primary-nav")
    extensions = (
        "lora",
    )
    # owner 2026-12-05 (#94): the header has one entry for every dashboard and extension screen, /dashboards; the
    # extensions' pages are listed on that index instead of in the header.
    entry = nav.locator('a[href="/dashboards"]')
    expect(entry).to_have_count(1)
    expect(entry).to_be_in_viewport(ratio=.98)
    for extension in extensions:
        expect(nav.locator(f'a[href="/{extension}"]')).to_have_count(0)
    assert not errors, errors
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(base + "/dashboards", wait_until="networkidle")
    index = page.locator("main")
    for extension in extensions:
        expect(index.locator(f'a[href="/{extension}"]')).to_have_count(1 if extension in installed else 0)
    if "lora" in installed:   # the extension says its board is on the new build (ExtensionNav.board, kura-lora 0.58.0)
        row = index.locator("tr", has=page.locator('a[href="/lora"]'))
        expect(row).to_contain_text("新しい作り")
        expect(row).to_contain_text("使用の承認")
    # #114: a DataTable whose rows share a key says so instead of stopping the page — and the build stops here
    expect(page.locator("[data-dt-duplicate-keys]")).to_have_count(0)
    assert not [m for m in console_errors if "duplicate row keys" in m], console_errors
    assert not errors, errors
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.close()
    return {"width": width, "installed_extensions": sorted(installed)}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
