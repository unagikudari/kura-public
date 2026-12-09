"""#284: the three self-made source spellings read into post_generation, with the examples of 12-06; a reference image
is never a derived_from link (its author is someone else), and anything else is kept as unreadable."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("pgb", ROOT / "scripts" / "post_generation_backfill.py")
pgb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pgb)


def test_the_url_spelling_gives_a_batch_per_host_and_stem():
    a = pgb.parse("comfyui://host-a/anima_00023_.png")
    b = pgb.parse("comfyui://host-a/anima_00002_.png")
    c = pgb.parse("comfyui://host-b/anima_00002_.png")
    assert a["read_from"] == "comfyui_url" and a["batch"] == b["batch"] == "comfyui://host-a/anima" != c["batch"]
    assert pgb.parse("comfyui://host-c/kura-send-test.png")["batch"] == "comfyui://host-c/kura-send-test"


def test_the_field_spelling_keeps_the_reference_apart_from_derivation():
    r = pgb.parse("comfyui | model=NoobAI-XL-v1.1 (eps) | seed=2655863099 | ref=kura:631463 | sekali_p 再現 v1 "
                  "(cfg4.0 euler_a 30step 832x1216) | prompt: masterpiece, best quality, 1girl solo")
    assert r["read_from"] == "comfyui_fields" and r["model"] == "NoobAI-XL-v1.1 (eps)" and r["seed"] == 2655863099
    assert r["reference_post_id"] == 631463 and r["derived_from"] is None
    assert r["prompt"].startswith("masterpiece") and r["note"].startswith("sekali_p 再現 v1")
    v = pgb.parse("comfyui | model=wan_animate_2_distill_int8 | ref=kura:863722 | ダンス (手本: Mixkit 43210)")
    assert v["seed"] is None and v["reference_post_id"] == 863722 and v["batch"] == "comfyui|wan_animate_2_distill_int8|863722"


def test_a_comfy_conversion_of_a_post_is_derived_from_it():
    r = pgb.parse("kura:240905 | comfy-mono d0.2 (801792 中央列採用)")
    assert r["read_from"] == "kura_conversion" and r["derived_from"] == 240905
    assert r["batch"] == pgb.parse("kura:240906 | comfy-mono d0.2 (801792 中央列採用)")["batch"]


def test_anything_else_is_kept_unreadable():
    r = pgb.parse("node comfyui-wan Wan-Animate 2; reference = official Es (ALTER EGO) art; es-turn_002.png")
    assert r["read_from"] == "unreadable" and r["batch"] is None and r["derived_from"] is None


def test_a_source_of_several_lines_is_read_from_the_line_in_a_known_spelling():
    """post.source holds one source per line; the comfy line may come first or after a posted URL (12-06 dry run:
    2,035 of 3,964 were unreadable only because of a second line)."""
    assert pgb.parse("comfyui://host-a/a_00001_.png\nhttps://example.test/1")["read_from"] == "comfyui_url"
    assert pgb.parse("https://example.test/3\ncomfyui://host-b/b.png")["batch"] == "comfyui://host-b/b"
    two = pgb.parse("comfyui | model=M | seed=7 | note\nhttps://example.test/2")
    assert (two["read_from"], two["seed"], two["note"]) == ("comfyui_fields", 7, "note")
    assert pgb.parse("https://example.test/4\nsomething comfy")["read_from"] == "unreadable"


def test_a_named_batch_keeps_the_rest_as_its_note():
    """12-06 sample: 'comfyui://<batch> | <scene>-<n> <lora or note>' — read as the batch, the rest whole, nothing split."""
    r = pgb.parse("comfyui://batch-one | scene_a-23 some-lora-v2:1.0")
    assert (r["read_from"], r["batch"], r["note"], r["seed"]) == ("comfyui_batch", "comfyui://batch-one", "scene_a-23 some-lora-v2:1.0", None)
    assert pgb.parse("host-a comfyui-wan Wan-Animate 2; reference = x; f_002.png")["read_from"] == "unreadable"
