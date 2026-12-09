"""/lora's 使用の承認 table (owner 2026-12-04, via primary-cc-2: 「学習前の承認は一切なし、承認箱に入るのは出来上がったモデルだけ・
比較 pool 付き・owner が後でまとめて使うかを決める」): the finished models, the auto gate's verdict as written, the teacher
pool and the without/with-LoRA comparison pool, as a full-width table with state colour + label, a filtering legend, column
sort and a text filter. Anyone but the owner's browser login sees 使用を承認 disabled with the reason; the owner's press
sends the model's name. A model without its comparison pool cannot be approved yet; a failed release shows its output and
can be pressed again. Fake API only; the fixture refuses every write (405), which the row must report."""
import importlib.util
import json
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("sidebar", HERE / "lora-sidebar.browser.py")
sidebar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sidebar)
fixture = sidebar.fixture
state = HERE.parents[1] / ".kura-extensions.json"
installed = {entry["id"] for entry in json.loads(state.read_text())["extensions"]} if state.exists() else set()


def item(name, state, cmp=12091, gate=True, release=None, finished="2026-12-05 01:00:00", **extra):
    ag = None if gate is None else dict(pass_=gate, reasons=[] if gate else ["年齢セットで保留 [1, 2]", "教師が min_count 未満"],
                                        notes=None, basefirst="0/4", policy="v8", base_model="anima")
    if ag:
        ag["pass"] = ag.pop("pass_")
    return dict(name=name, finished_at=finished, steps=1200, output=f"{name}.safetensors", cmp_pool=cmp, pool=12069,
                pool_hash="86c00b0b2ab1aae7", teachers=40, written_at=1796300000, readable=True, state=state, autogate=ag,
                release=release, note=None, proposal=None) | extra


NOTE = "不要 (preset 経由で LoRA なし 8/8 = あり 8/8、pool 12283) — 使わない提案"
ITEMS = [item("reverse-cowgirl-anima-v2", "use_waiting"),
         item("reverse-cowgirl-anima-v1", "unneeded", cmp=12283, gate=None, note=NOTE, proposal="unneeded"),
         item("stepping-anima-v3", "cmp_waiting", cmp=None, finished="2026-12-05 02:00:00"),
         item("sleep-molestation-anima-v3", "use_waiting", gate=None, cmp=12093, finished="2026-12-04 23:50:00"),
         item("footjob-anima-v2", "use_waiting", release=dict(state="failed", tail="rsync: connection refused")),
         item("paizuri-anima-v3", "in_use", release=dict(state="done", tail="released paizuri-anima-v3"))]
CAN = {"value": False}
before = fixture.response


def response(url):
    if urlparse(url).path == "/api/lora/approvals":
        return dict(items=ITEMS, can_approve=CAN["value"], server_now=1796300000)
    return before(url)


fixture.response = response
fixture.f.response = response
fixture.f.f.response = response
NAMES = "() => [...document.querySelectorAll('section.approvals tbody tr[data-key]')].map(r => r.dataset.key)"


def exercise(context, base, width, phone, evidence):
    if "lora" not in installed:
        return {"width": width, "skipped": "lora not installed"}
    out = {"width": width}
    for can in (False, True):
        CAN["value"] = can
        page = context.new_page()
        errors, posts = [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("request", lambda r: r.method == "POST" and "/api/lora/approvals/" in r.url and posts.append((r.url.rsplit("/", 1)[1], r.post_data)))
        page.goto(base + "/lora", wait_until="networkidle")
        box = page.locator("section.approvals")
        box.locator("tbody tr").first.wait_for()
        assert "3 件" in box.locator("h2").inner_text()
        # 未決 by default: use approvals (a failed release is one again: release.sh leaves no .use) then the comparison wait;
        # a released one is hidden
        assert page.evaluate(NAMES) == ["footjob-anima-v2", "reverse-cowgirl-anima-v2", "sleep-molestation-anima-v3",
                                        "reverse-cowgirl-anima-v1", "stepping-anima-v3"], page.evaluate(NAMES)
        assert "年齢確認" not in box.inner_text()     # owner 12-05 「使っていい」: no age hold in the box
        # primary-cc-2 12-05: the trained note stands out under the name; 不要の提案 waits in the owner's list, still pressable
        un = box.locator("tr[data-key='reverse-cowgirl-anima-v1']")
        assert NOTE in box.locator(".note[data-note-for='reverse-cowgirl-anima-v1']").inner_text() and "不要の提案" in un.locator(".badge").inner_text()
        assert un.locator("button.approve").inner_text().strip() == "それでも使用を承認"
        assert box.locator("[data-note-for]").count() == 1
        rc = box.locator("tr[data-key='reverse-cowgirl-anima-v2']")
        assert "使用承認待ち" in rc.locator(".badge").inner_text()
        assert "比較 pool 12091" in rc.inner_text() and "✓ 通過" in rc.locator(".gate").inner_text() and "pool 12069" in rc.inner_text()
        assert rc.locator("button.approve").inner_text().strip() == "使用を承認"
        st = box.locator("tr[data-key='stepping-anima-v3']")
        assert st.locator("button.approve").count() == 0 and "確認の描画待ち" in st.inner_text() and "比較待ち" in st.inner_text()
        assert "判定なし" in box.locator("tr[data-key='sleep-molestation-anima-v3'] .gate").inner_text()
        fj = box.locator("tr[data-key='footjob-anima-v2']")
        assert "rsync: connection refused" in fj.inner_text() and fj.locator("button.approve").inner_text().strip() == "もう一度配布"
        if not can:
            assert rc.locator("button.approve").is_disabled() and box.locator(".who").count() == 1
            box.locator(".dt-legend button", has_text="比較待ち").click()
            assert page.evaluate(NAMES) == ["stepping-anima-v3"]
            box.locator(".dt-legend button", has_text="比較待ち").click()
            box.locator("select").select_option("all")
            assert len(page.evaluate(NAMES)) == 6
            assert "✓ live に配布済み" in box.locator("tr[data-key='paizuri-anima-v3']").inner_text()
            box.locator("input.dt-q").fill("12093")
            assert page.evaluate(NAMES) == ["sleep-molestation-anima-v3"]
            box.locator("input.dt-q").fill("8/8")
            assert page.evaluate(NAMES) == ["reverse-cowgirl-anima-v1"]
            box.locator("input.dt-q").fill("")
            box.locator("thead").get_by_role("button", name="LoRA", exact=True).click()
            assert page.evaluate(NAMES) == ["footjob-anima-v2", "paizuri-anima-v3", "reverse-cowgirl-anima-v1",
                                            "reverse-cowgirl-anima-v2", "sleep-molestation-anima-v3",
                                            "stepping-anima-v3"], page.evaluate(NAMES)
            out["viewer"] = "disabled"
        else:
            assert rc.locator("button.approve").is_enabled() and box.locator(".who").count() == 0
            rc.locator("button.approve").click()
            rc.locator(".res.bad").wait_for()
            assert posts == [("use", json.dumps({"name": "reverse-cowgirl-anima-v2"}, separators=(",", ":")))], posts
            out["owner"] = "use approval sends the name; a refusal is shown"
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if evidence:
            page.screenshot(path=str(evidence / f"lora-approvals-{'owner' if can else 'viewer'}-{width}.png"))
        assert not errors, errors
        page.close()
    fixture.f.f.WRITES.clear()    # the owner's press was refused by the fixture on purpose
    return out


fixture.exercise = exercise
if __name__ == "__main__":
    fixture.main()
