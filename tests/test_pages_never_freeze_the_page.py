"""Owner 12-06: 『年齢の確認を含む画面で上下左右のスクロールが効かない』. Six screens wrote :global(html)/:global(body)
{ overflow: hidden }; Svelte keeps a loaded screen's CSS in the document, so every other page froze. A screen holds
the page still only through ViewportLock (one rule in app.css under html[data-viewport-lock], removed on unmount)."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web" / "src"
GLOBAL_ROOT = re.compile(r":global\(\s*(html|body|:root)\s*\)[^{]*\{([^}]*)\}", re.S)
FREEZE = re.compile(r"\b(overflow(-[xy])?|height|position)\s*:", re.I)


def test_no_screen_sets_html_or_body_overflow_or_height():
    found = []
    # core's own screens; a composed extension's overlay is checked in its own repository
    tracked = subprocess.run(["git", "-C", str(ROOT), "ls-files", "web/src/*.svelte", "web/src/**/*.svelte"],
                             capture_output=True, text=True, check=True).stdout.split()
    for f in (ROOT / t for t in tracked):
        for m in GLOBAL_ROOT.finditer(f.read_text(encoding="utf-8")):
            if FREEZE.search(m.group(2)):
                found.append(f"{f.relative_to(WEB)}: :global({m.group(1)}) {{{m.group(2).strip()[:60]}}}")
    assert not found, "use <ViewportLock /> instead of locking html/body from a screen:\n" + "\n".join(found)


def test_the_lock_lives_in_one_place_and_is_released():
    css = (WEB / "app.css").read_text(encoding="utf-8")
    assert "html[data-viewport-lock], html[data-viewport-lock] body { overflow: hidden;" in css
    lock = (WEB / "lib" / "components" / "ViewportLock.svelte").read_text(encoding="utf-8")
    assert "delete root.dataset.viewportLock" in lock      # unmounting gives the page its scrolling back
