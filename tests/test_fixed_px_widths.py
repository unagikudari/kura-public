"""#289: no web source file gains a fixed px width (docs/notes/layout-width.md); the recorded debts only shrink."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fixed_px_widths", ROOT / "scripts" / "devtools" / "fixed_px_widths.py")
F = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F)


def test_no_file_gains_a_fixed_px_width():
    r = F.scan()
    assert not r["grown"], (f"fixed px widths grew: {r['grown']}. Build the width from relative values (% fr rem clamp "
                            "minmax, a container query) — do not raise the debt in release/fixed_px_widths.json.")


def test_what_counts_as_a_width():
    found = F.count(".a{width:240px} .b{border:1px solid} .c{max-width:1px} .d{grid-template-columns:120px 1fr}"
                    " .e{padding:12px} .f{flex:0 0 18rem} .g{flex:0 0 200px} .h{min-width:min(100%, 22rem)}")
    assert [d.split(":")[0] for _, d in found] == ["width", "grid-template-columns", "flex"]


def test_a_one_line_media_query_is_not_a_width():
    """#300: `@media (max-width: 30em) { .x { padding: 0 12px` was counted — the value ran past the `{` into the padding."""
    assert F.count("@media (max-width: 30em) { .x { padding: 0 12px 16px } }") == []
    assert len(F.count("@media (max-width: 30em) { .x { width: 240px } }")) == 1


def test_the_debts_name_only_files_that_still_have_some():
    r = F.scan()
    debts = __import__("json").loads((ROOT / "release" / "fixed_px_widths.json").read_text())["debts"]
    stale = {p: n for p, n in debts.items() if r["files"].get(p, 0) < n}
    assert not stale, f"these debts can be lowered: {stale} — run scripts/devtools/fixed_px_widths.py --tighten"
