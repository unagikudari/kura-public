"""The LoRA pages scroll up and down on a phone and on a PC (owner 2026-12-01: /lora/compare
上下にスクロールできない). html/body are overflow:hidden in the app frame, so a page that relies on
the document scrolling cannot be scrolled at all. Each page gets a tall block appended to its
content, is swiped (touch) or wheeled (mouse), and its last line must come into view."""
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("fixture", HERE / "compact-tag-filter.browser.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
state = HERE.parents[1] / ".kura-extensions.json"
installed = {entry["id"] for entry in json.loads(state.read_text())["extensions"]} if state.exists() else set()

PAGES = {"/lora/compare?family=x": "main.compare", "/lora/analysis": "main.analysis", "/lora": "main.lora-page .inner"}
TALL = """sel => { const host = document.querySelector(sel); const block = document.createElement('div');
  block.id = 'scroll-probe'; block.style.height = (innerHeight * 3) + 'px'; block.style.position = 'relative';
  const end = document.createElement('p'); end.id = 'scroll-end'; end.textContent = 'end';
  end.style.position = 'absolute'; end.style.bottom = '0'; block.append(end); host.append(block); }"""
END_SEEN = "() => { const r = document.getElementById('scroll-end').getBoundingClientRect(); return r.bottom <= innerHeight + 1 && r.top >= 0; }"


def exercise(context, base, width, phone, evidence):
    if "lora" not in installed:
        return {"width": width, "skipped": "lora not installed"}
    seen = {}
    for path, sel in PAGES.items():
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(base + path, wait_until="networkidle")
        page.locator(sel).first.wait_for()
        page.evaluate(TALL, sel)
        assert not page.evaluate(END_SEEN), path
        height = page.viewport_size["height"]
        for _ in range(12):
            if page.evaluate(END_SEEN):
                break
            if phone:
                cdp = context.new_cdp_session(page)
                x, y = width / 2, height * .8
                cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
                for i in range(1, 11):
                    cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - i * height * .06}]})
                cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
                cdp.detach()
            else:
                page.mouse.move(width / 2, height / 2)
                page.mouse.wheel(0, height)
            page.wait_for_timeout(250)
        assert page.evaluate(END_SEEN), f"{path} at {width}px: the end of the page cannot be scrolled into view"
        if evidence:
            page.screenshot(path=str(evidence / f"lora-scroll-{path.strip('/').split('?')[0].replace('/', '_')}-{width}.png"))
        assert not errors, errors
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), path
        seen[path] = True
        page.close()
    return {"width": width, "end_reached": seen}


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
