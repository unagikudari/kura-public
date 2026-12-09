"""#385: a screen does not gain layout of its own (docs/notes/ui-layout-scroll.md §3) — layout comes from the parts in
web/src/lib/layout; the recorded debts in release/screen_layout.json only shrink."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("screen_layout", ROOT / "scripts" / "devtools" / "screen_layout.py")
S = importlib.util.module_from_spec(spec)
spec.loader.exec_module(S)


def test_no_screen_gains_layout():
    r = S.scan()
    assert not r["grown"], (f"layout written in a screen grew: {r['grown']}. Use the parts in web/src/lib/layout (Stack Row "
                            "Sidebar Grid Scroll Layer) — do not raise the debt in release/screen_layout.json.")


def test_what_counts_as_layout():
    found = S.count("<div></div>\n<style>\n .a{display:flex} .b{display:inline-grid} .c{display:block}\n"
                    " .d{position:sticky;top:0} .e{position:relative} .f{overflow-x:auto} .g{overflow:visible}\n"
                    " .h{z-index:3} .i{max-height:calc(100dvh - 2rem)} .j{color:red;margin:1rem}\n"
                    " /* .k{display:flex} */\n</style>")
    assert [d.split(":")[0] for _, d in found] == ["display", "display", "position", "overflow-x", "z-index", "max-height"]
    assert [ln for ln, _ in found] == [3, 3, 4, 4, 5, 5]
    assert S.count("<script>const s = 'display: flex';</script><p>display:flex</p>") == []   # only inside <style>


def test_the_debts_name_only_files_that_still_have_some():
    r = S.scan()
    debts = json.loads((ROOT / "release" / "screen_layout.json").read_text())["debts"]
    stale = {p: n for p, n in debts.items() if r["files"].get(p, 0) < n}
    assert not stale, f"these debts can be lowered: {stale} — run scripts/devtools/screen_layout.py --tighten"
