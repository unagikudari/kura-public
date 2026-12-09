"""0280: a summary may say only what its source says — the machine check (docs/notes/tag-description-provenance.md)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("tdw", ROOT / "scripts/tag_description_write.py")
W = importlib.util.module_from_spec(spec)
spec.loader.exec_module(W)

BODY = """h4. Appearance
[[Reze (chainsaw man)|Reze]] has dark purple hair tied in a bun and green eyes. She often wears a black choker.
* !post #9040512
h4. See also
* [[bomb hybrid (chainsaw man)]]"""


def test_plain_drops_markup_and_post_embeds():
    out = W.plain(BODY)
    assert "Reze has dark purple hair" in out and "!post" not in out and "[[" not in out


def test_quotes_must_be_in_the_source():
    good = [{"claim_ja": "紫の髪", "quote": "dark purple hair tied in a bun"}, {"claim_ja": "緑の目", "quote": "green eyes"}]
    assert W.check("紫の髪をお団子にまとめ、緑の目。", good, BODY, category="character", age_tag=False) == []
    bad = [{"claim_ja": "赤い服", "quote": "a red dress"}]
    why = W.check("赤い服を着ている。", bad, BODY, category="character", age_tag=False)
    assert any("quote not in the source" in w for w in why) and any("colour 赤" in w for w in why)


def test_a_colour_without_its_quote_fails():
    claims = [{"claim_ja": "髪", "quote": "dark purple hair"}]
    why = W.check("金髪で緑の目。", claims, BODY, category="character", age_tag=False)
    assert any("colour 金" in w for w in why) and any("colour 緑" in w for w in why)


def test_age_words_and_empty_characters_fail():
    claims = [{"claim_ja": "髪", "quote": "dark purple hair"}]
    assert "age word" in W.check("紫の髪の少女。", claims, BODY, category="character", age_tag=False)
    assert any("character without" in w for w in
               W.check("チェンソーマンの人物。", [{"claim_ja": "x", "quote": "reze"}], BODY, category="character",
                       age_tag=False))


def test_an_excerpt_quotes_the_source_untranslated():
    out = W.excerpt(BODY, "reze_(chainsaw_man)")
    assert out.startswith("Reze has dark purple hair") and out.endswith("（出典: Danbooru docs reze_(chainsaw_man)）")


SPITROAST = """A sex position where a person is penetrated from both ends at the same time: one partner in the mouth and
another in the vagina or anus. See also [[double penetration]]."""


def test_an_insertion_act_names_its_orifices_and_each_is_quoted():
    """owner 12-06 「どの穴とどの穴なのかを正確に書かないと判断を誤る。口と膣？」"""
    good = [{"claim_ja": "口", "quote": "one partner in the mouth"},
            {"claim_ja": "膣か肛門", "quote": "another in the vagina or anus"}]
    assert W.check("口と、膣または肛門に同時に挿入されている。", good, SPITROAST, category="sex_act", age_tag=False) == []
    vague = [{"claim_ja": "両端", "quote": "penetrated from both ends at the same time"}]
    assert "an insertion act without the orifices named" in W.check(
        "前後から同時に挿入されている。", vague, SPITROAST, category="sex_act", age_tag=False)
    wrong = [{"claim_ja": "両端", "quote": "penetrated from both ends at the same time"}]
    why = W.check("膣と肛門に同時に挿入されている。", wrong, SPITROAST, category="sex_act", age_tag=False)
    assert any("orifice 膣" in w for w in why) and any("orifice 肛門" in w for w in why)


def test_a_character_names_three_things_that_can_be_seen():
    """owner 12-06 「キャラの特徴を全然説明していないタグもある」: one feature is not enough; 3 or more."""
    claims = [{"claim_ja": "紫の髪", "quote": "dark purple hair"}]
    why = W.check("紫の髪のキャラクター。", claims, BODY, category="character", age_tag=False)
    assert any("1 thing(s) that can be seen" in w for w in why)
    full = [{"claim_ja": "紫の髪をお団子", "quote": "dark purple hair tied in a bun"},
            {"claim_ja": "緑の目", "quote": "green eyes"}, {"claim_ja": "チョーカー", "quote": "a black choker"}]
    assert W.check("紫の髪をお団子にまとめ、緑の目で、黒いチョーカーを着けている。", full, BODY, category="character",
                   age_tag=False) == []


def test_features_count_what_can_be_seen_not_words_that_look_like_it():
    assert W.features("二人目が目立つ三角の構図。") == set()            # 目 and 角 inside other words
    assert {"hair colour", "hair style", "eyes"} <= W.features("銀髪のロングヘアで赤い瞳。")
    seen = W.features("黒いコートと手袋、頭の角。")
    assert {"clothing:コート", "clothing:手袋"} <= seen and any(k.startswith("body:") for k in seen)
    assert len(W.features("服を着ている。")) == 1                        # 'the clothes' counts once and adds to nothing


def test_the_appearance_section_comes_first():
    body = "Long history of the character.\nh4. Appearance\nShe has silver hair and red eyes.\nh4. See also\n* x"
    assert W.appearance_section(body) == "She has silver hair and red eyes."
    assert W.appearance_section("No sections here.") == ""


def test_co_occurrence_is_quotable_and_must_be_cited():
    cooc = "Kura co-occurrence (of 40 Kura posts with this tag): blonde_hair on 99%; brown_eyes on 72%; kimono on 30%"
    thin_body = "A character from the series."
    claims = [{"claim_ja": "金髪", "quote": "blonde_hair on 99%"}, {"claim_ja": "茶色の目", "quote": "brown_eyes on 72%"},
              {"claim_ja": "着物", "quote": "kimono on 30%"}]
    desc = "Kura の投稿では金髪・茶色の目・着物が多い (共起から)。"
    assert W.check(desc, claims, thin_body, category="character", age_tag=False, cooc=cooc) == []
    assert any("quote not in the source" in w for w in W.check(desc, claims, thin_body, category="character",
                                                               age_tag=False))      # not given: not quotable
    assert W.source_note("x", 40, True) == "（出典: Danbooru docs x、共起から: Kura の 40 枚）"


def test_a_sentence_no_quoted_claim_supports_is_cut():
    """#454 (12-06): foreskin's summary carried a sentence its source does not say; only supported sentences stay."""
    body = "The foreskin is the skin covering the glans of the penis."
    claims = [{"claim_ja": "陰茎の亀頭を覆う皮膚", "quote": "skin covering the glans of the penis"},
              {"claim_ja": "日本では露出が一般的", "quote": "in Japan exposure is common"}]          # not in the source
    desc = "陰茎の亀頭を覆う皮膚である。日本では亀頭が露出している描画が一般的である。"
    kept, cut = W.supported(desc, claims, body)
    assert kept == "陰茎の亀頭を覆う皮膚である。" and cut == ["日本では亀頭が露出している描画が一般的である。"]


def test_co_occurrence_claims_support_sentences_too():
    cooc = "Kura co-occurrence (of 40 Kura posts with this tag): blonde_hair on 99%"
    kept, cut = W.supported("Kura の投稿では金髪が多い。", [{"claim_ja": "Kura の投稿では金髪が多い", "quote": "blonde_hair on 99%"}],
                            "A character.", cooc)
    assert kept and not cut


def test_a_co_occurrence_sentence_is_checked_against_the_counts_by_machine():
    """The lead 12-06: colours, styles and numbers in 「Kura の投稿では…」 must be in the co-occurrence line."""
    cooc = "Kura co-occurrence (of 40 Kura posts with this tag): blonde_hair on 99%; twintails on 46%; brown_eyes on 72%"
    assert W.cooccurrence_errors("Kura の投稿では金髪とツインテール、茶色の瞳が多い。", cooc) == []
    why = W.cooccurrence_errors("Kura の投稿では銀髪とポニーテールが 80% で多い。", cooc)
    assert any("銀" in w for w in why) and any("ポニーテール" in w for w in why) and any("80" in w for w in why)
    assert W.cooccurrence_errors("銀髪のキャラクター。", cooc) == []          # not a sentence about Kura's posts
    assert W.cooccurrence_errors("Kura の投稿では銀髪が多い。", "") == []      # no counts given: nothing to check here


def test_a_legwear_word_needs_its_own_english_word_in_a_quote():
    """12-07: thighhighs written タイツ or ニーソックス was the writer's commonest mistranslation."""
    body = "She wears white thighhighs and a maid apron."
    wrong = [{"claim_ja": "白いタイツ", "quote": "white thighhighs"}]
    assert any("legwear タイツ" in w for w in W.check("白いタイツを履いている。", wrong, body, category="other", age_tag=False))
    right = [{"claim_ja": "白いニーハイ", "quote": "white thighhighs"}]
    assert not any("legwear" in w for w in W.check("白いニーハイを履いている。", right, body, category="other", age_tag=False))
