#!/usr/bin/env python3
"""Write tag descriptions from their fetched source, cheaply, and never say what the source does not (0280,
docs/notes/tag-description-provenance.md; owner 12-06 「安く効率的に」「もちろん間違っているのはなしだ」).

For each tag with a fetched docs page (tag_docs_source) whose current description is not a checked one made from that
same page:
  1. a local model (the judging jobs' shared endpoint, vlm-proxy) turns the page into 1–3 Japanese sentences, and must
     quote the page for every claim;
  2. a machine check: a sentence no quoted claim supports is cut (#454); every quote is in the page, every colour word
     has its English colour in a quote, no age word (outside the age tags), a character names 3+ things that can be
     seen, a source is cited. Pass -> 'verified';
  3. fail -> the page's own first sentences, quoted untranslated ('excerpt': correct English beats wrong Japanese);
     no usable page -> nothing written (the tag stays undescribed and is not shown for review);
  4. every verified description is audited right away with a different prompt (the source and the description side by
     side, #453); a reported error replaces it with the excerpt before anyone sees it. Each audit carries its batch
     (#455): the error rate per batch is
       SELECT checks->>'batch', count(*), count(*) FILTER (WHERE NOT (checks->>'ok')::boolean)
       FROM tag_description_event WHERE kind = 'audited' GROUP BY 1;
     --audit-existing audits the model's verified descriptions that were never audited.
The age tags (age_tag) are never summarised: excerpt only, plus how Kura handles them.

    scripts/tag_description_write.py --limit 50
    scripts/tag_description_write.py --audit-existing --limit 500
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ENDPOINT = "http://127.0.0.1:8095/v1/chat/completions"
COLOURS = {"金": ("blond", "gold", "yellow"), "銀": ("silver", "white", "grey", "gray"), "黒": ("black",),
           "赤": ("red", "crimson"), "青": ("blue",), "緑": ("green",), "紫": ("purple", "violet", "lavender"),
           "桃": ("pink",), "ピンク": ("pink",), "白": ("white",), "茶": ("brown",), "灰": ("grey", "gray"),
           "橙": ("orange",), "オレンジ": ("orange",), "水色": ("light blue", "aqua", "cyan")}
# legwear is the writer's commonest mistranslation (12-07: 10 of 41 audit failures — "thighhighs" written タイツ or
# ニーソックス): a legwear word needs its own English word in a quote, as a colour does
LEGWEAR = {"タイツ": ("pantyhose", "tights"), "パンスト": ("pantyhose",), "ストッキング": ("stockings", "pantyhose"),
           "ニーソ": ("kneehighs", "kneehigh"), "ニーハイ": ("thighhighs",), "サイハイ": ("thighhighs",),
           "オーバーニー": ("thighhighs",), "レギンス": ("leggings",), "ルーズソックス": ("loose_socks", "loose socks")}
# owner 12-06 「どの穴とどの穴なのかを正確に書かないと判断を誤る」: an insertion act names the orifices, each backed by a quote
ORIFICES = {"口": ("mouth", "oral", "throat"), "膣": ("vagina", "vaginal", "pussy"), "肛門": ("anus", "anal", "ass")}
INSERTION = re.compile(r"penetrat|insert|inside the|spitroast|spit roast", re.I)
AGE_WORDS = re.compile(r"少女|少年|幼|子供|子ども|こども|歳|年齢|ロリ|ショタ|若い|\byoung\b|\bchild|\bloli|\bshota")
# owner 12-06 「キャラの特徴を全然説明していないタグもある」: a character's summary names at least 3 things that can be
# seen — hair colour, hair style, eyes, a usual piece of clothing or belonging, a body feature. One is not enough.
MIN_FEATURES = 3
_COLOUR = "金|銀|黒|茶|赤|白|青|緑|紫|桃|ピンク|水色|灰|橙|オレンジ|ブロンド|黄|紺|藍|栗"
FEATURES = (
    ("hair colour", rf"(?:{_COLOUR})[色い]?(?:の|な)?(?:長い|短い)?(?:髪|ヘア)|髪[はがの]?[^。、]{{0,4}}(?:{_COLOUR})|[a-z]+_hair\b|\b(?:blonde?|black|brown|red|blue|green|purple|pink|white|silver|grey|gray|orange|aqua) hair"),
    ("hair style", r"ツインテール|ポニーテール|サイドテール|三つ編み|お団子|アホ毛|前髪|ボブ|おさげ|縦ロール|ドリル|ロングヘア|ショートヘア|長い髪|短い髪|長髪|短髪|ストレート|ウェーブ|編み込み|\b(?:twintails|ponytail|side_ponytail|braids?|hair_bun|double_bun|ahoge|bangs|bob_cut|long_hair|short_hair|drill_hair)\b"),
    ("eyes", rf"(?:{_COLOUR}|大き|細|つり|吊り|たれ|垂れ|鋭|丸)[色いな]?の?目|目[はがの]?(?:色|{_COLOUR})|瞳|眼(?!鏡)|オッドアイ|"
             r"[a-z]+_eyes\b|\beyes\b"),
    ("clothing", r"制服|ドレス|スカート|着物|和服|浴衣|鎧|マント|ケープ|コート|ジャケット|手袋|ブーツ|ストッキング|タイツ|ニーソ|水着|メイド服|セーラー|ブレザー|パーカー|シャツ|ネクタイ|ベスト|ローブ|帽子|眼鏡|メガネ|リボン|マフラー|スーツ|エプロン|レオタード|ボディスーツ|チョーカー|ヘアバンド|カチューシャ|髪飾り|ヘッドホン|靴|ソックス|靴下|袴|衣装|服"),
    ("belonging", r"剣|刀|武器|杖|銃|弓|槍|盾|鎌|斧|楽器|ギター|本を|鞄|バッグ|ぬいぐるみ"),
    ("body", r"(?:頭の|本の|の|な|い)角|角が|ツノ|獣耳|猫耳|狐耳|犬耳|兎耳|うさ耳|エルフ耳|尖った耳|尻尾|しっぽ|翼|羽|肌|傷|ほくろ|牙|光輪|ハロー|刺青|タトゥー|義手|義足|そばかす|\b(?:horns?|animal_ears|cat_ears|fox_ears|tail|wings|halo|freckles|dark_skin|scar|mole|fangs)\b"),
)
_CLOTHING_EN = re.compile(r"\b[a-z]+(?:_[a-z]+)*_(?:dress|uniform|skirt|gloves|hat|ribbon|jacket|coat|boots|thighhighs|"
                          r"pantyhose|armor|cape|kimono|shirt|necktie|choker|hairband|headphones|glasses|bow)\b|\b(?:dress|"
                          r"glasses|choker|cape|kimono|thighhighs|pantyhose|serafuku|hairband|headphones)\b")


def features(desc: str) -> set[str]:
    """The distinct things that can be seen a description names: one per colour/style/eyes; each clothing word, belonging
    and body feature on its own (a coat and gloves are two things to recognise by)."""
    found: set[str] = set()
    for kind, pattern in FEATURES:
        for m in re.finditer(pattern, desc, re.I):
            found.add(kind if kind in ("hair colour", "hair style", "eyes") else f"{kind}:{m.group(0).lower()}")
    for m in _CLOTHING_EN.finditer(desc):
        found.add(f"clothing:{m.group(0).lower()}")
    if any(k.startswith("clothing:") and k not in ("clothing:服", "clothing:衣装") for k in found):
        found -= {"clothing:服", "clothing:衣装"}      # 'the clothes' adds nothing to a named piece of them
    return found


AGE_NOTE = "Kura ではこのタグの付いた post は学習から外し、年齢は owner の答えで決める (docs/notes/age-tag-accuracy.md)。"

PROMPT = """You write a short Japanese description of an image tag for a person who judges images.
Use ONLY facts stated in the SOURCE below. Do not add anything from your own knowledge. If the source does not say
something, do not write it. Never write any word about age.
{kind_rule}
Answer with JSON only: {{"description_ja": "1-3 short Japanese sentences", "claims": [{{"claim_ja": "...", "quote": "exact
words copied from the SOURCE that support this claim"}}]}}. Every fact in description_ja must be one claim with a quote.

TAG: {tag}
SOURCE (Danbooru docs {page}):
{body}{cooc}"""
COOC_RULE = """

KURA CO-OCCURRENCE (counts from Kura's own posts, not the docs. Use them for what can be seen when the docs does not say:
each claim quotes ONE item exactly as written, e.g. "blonde_hair on 99%", and the description says it comes from Kura's
co-occurrence, e.g. 「Kura の投稿では金髪が多い (共起から)」):
{lines}"""
KIND_RULE = {"character": "Say what can be seen to recognise the character: hair, eyes, clothes, build, items; the work "
                          "and role; how to tell them from look-alikes if the source says. Name clothes exactly as the "
                          "source does: when a Japanese word could mean something else (thighhighs are not タイツ or "
                          "ニーソックス), write the English word instead.",
             "other": "Say what must be visible for the tag to apply, what does not count, and the neighbouring tags it "
                      "is confused with if the source says.",
             "insertion": "This is a sexual act. Name exactly which orifices (口 mouth, 膣 vagina, 肛門 anus), what is inserted "
                          "and from how many participants, as the source says (e.g. 'the mouth and the vagina or anus'). "
                          "Say what must be visible, what does not count, and the neighbouring tags if the source says."}
AUDIT = """SOURCE (Danbooru docs, and possibly a line of Kura's own counts):
{body}

DESCRIPTION (Japanese):
{desc}

A line starting "Kura co-occurrence" lists tags and how often they appear on Kura's posts of this tag: a statement that
Kura's posts often show something (「Kura の投稿では…が多い」, 共起から) is supported when that thing is in the line.
Japanese renderings of the source's words count as support when they mean the same thing (e.g. "long hair" = 長い髪).
List each statement in the DESCRIPTION that the SOURCE does not support or contradicts. Answer JSON only:
{{"errors": ["..."]}} (an empty list when everything is supported)."""


def plain(body: str) -> str:
    """DText to plain text: links to their words, no headings, no post embeds, no URLs."""
    s = re.sub(r"\[\[([^|\]]+)\|([^\]]+)\]\]", r"\2", body)
    s = re.sub(r"\[\[([^\]]+)\]\]", r"\1", s)
    s = re.sub(r'"([^"]+)":\S+', r"\1", s)
    s = re.sub(r"^h\d\.\s*.*$", "", s, flags=re.M)          # headings are titles, not statements
    s = re.sub(r"^\s*\*?\s*!(post|asset) #\d+.*$", "", s, flags=re.M)
    s = re.sub(r"\[/?[a-z]+\]", "", s)
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.lower().replace("_", " ")).strip()


def excerpt(body: str, page: str, limit=220) -> str | None:
    first = next((p.strip() for p in plain(body).split("\n\n") if len(p.strip()) > 20 and not p.strip().startswith(
        ("See also", "Not to be confused", "External links"))), None)
    if not first:
        return None
    sentences = re.split(r"(?<=[.!?])\s+", first)
    out = ""
    for sent in sentences:
        if len(out) + len(sent) > limit and out:
            break
        out = (out + " " + sent).strip()
    return f"{out}（出典: Danbooru docs {page}）"


def appearance_section(body: str) -> str:
    """The docs's own appearance section (h4. Appearance / Design / Outfit…), plain: put first, so the start of a long page
    never crowds it out of the model's window."""
    m = re.search(r"^h\d\.\s*(?:appearance|design|outfits?|attire|description)\b[^\n]*\n(.*?)(?=^h\d\.|\Z)", body,
                  re.I | re.M | re.S)
    return plain(m.group(1)) if m else ""


COOC_TAGS = (r"(_hair|_eyes)$|^(twintails|ponytail|side_ponytail|braids?|twin_braids|hair_bun|double_bun|ahoge|horns|"
             r"animal_ears|cat_ears|fox_ears|wolf_ears|tail|wings|halo|dark_skin|freckles|glasses|hairband|hair_ornament|"
             r"hair_ribbon|hair_bow|hair_flower|hairclip|choker|scar|mole)$")
COOC_NOT = (r"nude|naked|pant(y|ies)|bra$|underwear|topless|bottomless|^no_|torn|_lift$|aside|_pull$|^open_|_removed$|"
            r"unworn|undress|cum|wet_|pubic_hair|armpit_hair|reverse_|eyebrows_|_visible_through|^bare_")
COOC = """/* kura:background description_cooccurrence */
WITH p AS (SELECT post_id FROM post_tag WHERE tag_id = %(t)s AND origin IS DISTINCT FROM 'tagger'
           ORDER BY post_id DESC LIMIT 2000),
     total AS (SELECT count(*) AS n FROM p)
SELECT n.name, count(*) AS c, (SELECT n FROM total)
FROM p JOIN post_tag pt ON pt.post_id = p.post_id
JOIN tag t ON t.id = pt.tag_id JOIN tag_category k ON k.id = t.category_id
JOIN tag_name n ON n.tag_id = t.id AND n.ord = 0
WHERE pt.tag_id <> %(t)s AND pt.origin IS DISTINCT FROM 'tagger' AND (k.name = 'clothing' OR n.name ~ %(want)s) AND n.name !~ %(not)s
  AND (SELECT n FROM total) >= 20
GROUP BY n.name HAVING count(*) >= greatest(5, 0.25 * (SELECT n FROM total)) AND count(*) > 0
ORDER BY count(*) DESC, n.name LIMIT 5"""
COOC_LABEL = "Kura co-occurrence"


def cooccurrence(cur, tag_id: int) -> tuple[str, int]:
    """Kura's own counts: the 5 hair/eyes/clothes/body tags most often on this character's posts (the latest 2,000), each
    on at least a quarter of them. Only rows the tagger did not write, on both sides (12-06: kitagawa_marin's posts carried
    blue_hair 11,694 times, 11,536 of them the tagger's; the other rows say blonde, gradient, pink, red eyes). Returns (the source line, posts counted); ('', 0) when nothing reaches the bar."""
    cur.execute(COOC, {"t": tag_id, "want": COOC_TAGS, "not": COOC_NOT})
    rows = cur.fetchall()
    if not rows:
        return "", 0
    total = rows[0][2]
    return (f"{COOC_LABEL} (of {total} Kura posts with this tag): "
            + "; ".join(f"{name} on {round(100 * c / total)}%" for name, c, _ in rows)), total


def source_note(page: str, cooc_posts: int, used_cooc: bool) -> str:
    return (f"（出典: Danbooru docs {page}、共起から: Kura の {cooc_posts} 枚）" if used_cooc
            else f"（出典: Danbooru docs {page}）")


def is_insertion(category: str, body: str) -> bool:
    return category in ("sex_act", "general") and bool(INSERTION.search(plain(body)))


def _bigrams(text: str) -> set[str]:
    t = re.sub(r"[\s、。，．・「」『』（）()【】:：,.!！?？\"'`]", "", text)
    return {t[i:i + 2] for i in range(len(t) - 1)} or ({t} if t else set())


SUPPORT_SHARE = 0.5


def supported(desc: str, claims, body: str, cooc: str = "") -> tuple[str, list[str]]:
    """The lead 12-06 (#454): every sentence of a summary rests on at least one claim whose quote is in the source —
    a claim is a sentence's support when half its words (character pairs) are in the sentence. Returns (the summary
    without the unsupported sentences, the sentences cut)."""
    src = norm(plain(body) + "\n" + cooc)
    backed = [_bigrams(str(c.get("claim_ja") or "")) for c in claims or []
              if norm(str(c.get("quote") or "")) and norm(str(c.get("quote") or "")) in src]
    kept, cut = [], []
    for sentence in [x for x in re.split(r"(?<=。)", desc) if x.strip()]:
        words = _bigrams(sentence)
        if any(b and len(b & words) >= SUPPORT_SHARE * len(b) for b in backed):
            kept.append(sentence)
        else:
            cut.append(sentence.strip())
    return "".join(kept).strip(), cut


STYLES = {"ツインテール": ("twintails",), "ポニーテール": ("ponytail",), "サイドテール": ("side_ponytail",),
          "三つ編み": ("braid",), "編み込み": ("braid",), "おさげ": ("braid",), "お団子": ("hair_bun", "double_bun"),
          "アホ毛": ("ahoge",), "ロングヘア": ("long_hair",), "長い髪": ("long_hair",), "長髪": ("long_hair",),
          "ショートヘア": ("short_hair",), "短い髪": ("short_hair",), "短髪": ("short_hair",), "ボブ": ("bob_cut",),
          "グラデーション": ("gradient_hair",), "前髪": ("bangs", "blunt_bangs"), "角": ("horns",),
          "猫耳": ("cat_ears",), "獣耳": ("animal_ears",), "尻尾": ("tail",), "翼": ("wings",), "眼鏡": ("glasses",),
          "メガネ": ("glasses",), "褐色": ("dark_skin",), "濃い肌": ("dark_skin",)}


def cooccurrence_errors(desc: str, cooc: str) -> list[str]:
    """The lead 12-06: a sentence about Kura's posts (共起から) is checked by machine against the counts it came from —
    every colour, style and number it names must be in the co-occurrence line; the model's audit is not trusted for it."""
    if not cooc:
        return []
    names = set(re.findall(r"([a-z][a-z_]*) on \d+%", cooc))
    numbers = set(re.findall(r"\d+", cooc))
    why = []
    for sentence in re.split(r"(?<=。)", desc):
        if not re.search(r"Kura|共起", sentence):
            continue
        for jp, en in COLOURS.items():
            if jp in sentence and not any(any(e in n for e in en) for n in names):
                why.append(f"co-occurrence: colour {jp} is not in Kura's counts")
        for jp, en in STYLES.items():
            if jp in sentence and not any(e in names for e in en):
                why.append(f"co-occurrence: {jp} is not in Kura's counts")
        for number in re.findall(r"\d+", sentence):
            if number not in numbers:
                why.append(f"co-occurrence: the number {number} is not in Kura's counts")
    return why


def check(desc: str, claims, body: str, *, category: str, age_tag: bool, cooc: str = "") -> list[str]:
    """Reasons the summary fails ([] = passes). cooc: Kura's co-occurrence line the model was given (quotable too)."""
    why = []
    src = norm(plain(body) + "\n" + cooc)
    quotes = []
    if not claims:
        why.append("no claims")
    for c in claims or []:
        q = norm(str(c.get("quote") or ""))
        if not q or q not in src:
            why.append(f"quote not in the source: {str(c.get('quote'))[:60]!r}")
        else:
            quotes.append(q)                 # only a quote found in the source can support a colour
    joined = " ".join(quotes)
    for jp, en in COLOURS.items():
        if jp in desc and not any(e in joined for e in en):
            why.append(f"colour {jp} has no quote")
    for jp, en in LEGWEAR.items():
        if jp in desc and not any(e.replace("_", " ") in joined for e in en):
            why.append(f"legwear {jp} has no quote of its own word ({'/'.join(en)})")
    if is_insertion(category, body):
        named = [jp for jp in ORIFICES if jp in desc]
        if not named:
            why.append("an insertion act without the orifices named")
        for jp in named:
            if not any(e in joined for e in ORIFICES[jp]):
                why.append(f"orifice {jp} has no quote")
    why += cooccurrence_errors(desc, cooc)
    if not age_tag and AGE_WORDS.search(desc):
        why.append("age word")
    if category == "character":
        seen = features(desc)
        if not seen:
            why.append("a character without anything that can be seen")
        elif len(seen) < MIN_FEATURES:
            why.append(f"a character with {len(seen)} thing(s) that can be seen (at least {MIN_FEATURES}): {sorted(seen)}")
    if not 10 <= len(desc) <= 300:
        why.append("length")
    if re.fullmatch(r"[^。]*のキャラクター[。]?", desc.strip()):
        why.append("only 'a character of'")
    return why


def ask(prompt: str, timeout=300, max_tokens=500):
    """One answer; an answer that is not JSON (12-06: the model looped on one phrase until the budget ran out) is asked once
    more with a repeat penalty."""
    try:
        return _ask(prompt, timeout, max_tokens, {})
    except json.JSONDecodeError:
        return _ask(prompt, timeout, max_tokens, {"repeat_penalty": 1.15, "frequency_penalty": 0.4})


def _ask(prompt: str, timeout, max_tokens, extra):
    # no hidden reasoning (12-06 smoke test: the model spent the whole 900-token budget thinking at ~9 tokens/s and wrote
    # no JSON); a description and its quotes fit in 500
    body = json.dumps({"messages": [{"role": "user", "content": prompt}], "temperature": 0, "max_tokens": max_tokens,
                       "chat_template_kwargs": {"enable_thinking": False},
                       "response_format": {"type": "json_object"}, **extra}).encode()
    req = urllib.request.Request(ENDPOINT, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        doc = json.load(r)
    text = doc["choices"][0]["message"]["content"]
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.M).strip()
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    return json.loads(text), "vlm-proxy:" + str(doc.get("model", "?")).split("/")[-1][:60]


TARGETS = """
SELECT w.tag_id, n.name, k.name AS category, w.page_name, w.source_url, w.docs_version, w.body, w.body_sha256,
       (a.tag_id IS NOT NULL) AS age_tag
FROM tag_docs_source w JOIN tag_name n ON n.tag_id = w.tag_id AND n.ord = 0
JOIN tag t ON t.id = w.tag_id JOIN tag_category k ON k.id = t.category_id
LEFT JOIN age_tag a ON a.tag_id = w.tag_id
LEFT JOIN tag_description_current d ON d.tag_id = w.tag_id
LEFT JOIN LATERAL (SELECT source_sha256 FROM tag_description_event e WHERE e.tag_id = w.tag_id AND e.kind = 'written'
                   ORDER BY e.id DESC LIMIT 1) last ON true
WHERE d.tag_id IS NULL OR d.flagged OR d.verification = 'unverified' OR n.name = ANY(%(redo)s)
   OR n.name = ANY(%(first)s)
   OR (d.verification IN ('verified', 'excerpt') AND last.source_sha256 IS DISTINCT FROM w.body_sha256)
ORDER BY (n.name <> ALL(%(first)s)), (n.name <> ALL(%(redo)s)), (a.tag_id IS NULL), (w.tag_id NOT IN (SELECT tag_id FROM tagger_review_need)), w.tag_id
LIMIT %(limit)s"""


CHARACTERS = """
SELECT n.name, d.description, (w.tag_id IS NOT NULL), t.post_count
FROM tag t JOIN tag_category k ON k.id = t.category_id AND k.name = 'character'
JOIN tag_name n ON n.tag_id = t.id AND n.ord = 0
JOIN tag_description_current d ON d.tag_id = t.id
LEFT JOIN tag_docs_source w ON w.tag_id = t.id
ORDER BY t.post_count DESC NULLS LAST, t.id"""


def fallback(conn, tag_id, body, page, category, checks) -> str | None:
    """The page's own words; a character's also gets Kura's co-occurrence, marked, when the words name too little."""
    desc = excerpt(body, page)
    if desc and category == "character" and len(features(desc)) < MIN_FEATURES:
        with conn.cursor() as cur:
            cooc_line, n = cooccurrence(cur, tag_id)
        if cooc_line:                        # the docs's words, then Kura's counts, each marked
            desc += f" 共起から (Kura の {n} 枚): " + "、".join(
                x.split(" on ")[0] + " " + x.split(" on ")[1] for x in cooc_line.split(": ", 1)[1].split("; "))
            checks["cooccurrence"] = cooc_line
    return desc


def audit(conn, tag_id, name, desc, body, cooc, *, batch, dry_run) -> list[str] | None:
    """The lead 12-06 (#453): every summary is checked again against its source right after it is written (the 10-sample
    audit found 2 wrong). Returns the errors ([] = ok, None = the check itself failed). Recorded with its batch (#455)."""
    try:
        # the same material the writer had: the appearance section first (12-06: on long pages it sat past the cut, and
        # makima's correct hair and eyes were reported as unsupported), Kura's co-occurrence beside it
        first = appearance_section(body)
        material = ((first + "\n\n") if first else "") + plain(body)
        out, writer = ask(AUDIT.format(body=material[:3000] + ("\n\n" + cooc if cooc else ""), desc=desc))
        found = [str(x) for x in (out.get("errors") or [])]
        # the lead 12-07: a sentence about Kura's co-occurrence is checked by machine (cooccurrence_errors) — the
        # model's judgement of it is not used, either way
        found = [x for x in found if not re.search(r"Kura|共起", x)]
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"tag": name, "audit": f"failed: {e}"[:200]}), flush=True)
        return None
    if not dry_run:
        with conn, conn.cursor() as cur:
            cur.execute("INSERT INTO tag_description_event (tag_id, kind, writer, checks) VALUES (%s, 'audited', %s, %s)",
                        (tag_id, writer, json.dumps({"ok": not found, "errors": found, "batch": batch}, ensure_ascii=False)))
    return found


EXISTING = """
SELECT d.tag_id, n.name, k.name, d.description, w.page_name, w.source_url, w.docs_version, w.body, w.body_sha256,
       e.checks->>'cooccurrence'
FROM tag_description_current d
JOIN tag_description_event e ON e.id = d.event_id
JOIN tag_name n ON n.tag_id = d.tag_id AND n.ord = 0
JOIN tag t ON t.id = d.tag_id JOIN tag_category k ON k.id = t.category_id
JOIN tag_docs_source w ON w.tag_id = d.tag_id
WHERE d.verification = 'verified' AND left(d.writer, 10) = 'vlm-proxy:' AND NOT d.flagged
  AND NOT EXISTS (SELECT 1 FROM tag_description_event a WHERE a.tag_id = d.tag_id AND a.kind = 'audited' AND a.id > d.event_id)
ORDER BY d.tag_id LIMIT %(limit)s"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--recheck-cooc", action="store_true",
                    help="apply the machine check of co-occurrence sentences to the verified descriptions written "
                         "with Kura's counts; a failure becomes the excerpt")
    ap.add_argument("--audit-existing", action="store_true",
                    help="only audit the model's verified descriptions that were never audited; a failure becomes an excerpt")
    ap.add_argument("--dry-run", action="store_true", help="print, write nothing")
    ap.add_argument("--tags", nargs="*", default=[], help="tags to write (again) first (an owner's report, its neighbours)")
    ap.add_argument("--count-characters", action="store_true",
                    help="count the character descriptions by things that can be seen (0, 1-2, 3+) and stop")
    ap.add_argument("--pace", action="store_true",
                    help="before each tag, wait on the node's shared thermal pace (tagger/thermal_pace.py)")
    ap.add_argument("--stop-at", default=None, metavar="HH:MM",
                    help="local time to stop starting new tags (the nightly run ends before the owner is back)")
    ap.add_argument("--record", default=None, metavar="PATH",
                    help="append the batch's one line, counted from tag_description_event, to this JSONL")
    ap.add_argument("--weak-characters", action="store_true",
                    help="write again the character descriptions that name fewer than 3 things that can be seen")
    args = ap.parse_args(argv)
    import psycopg2
    from api.config import DATABASE_URL_SYNC
    conn = psycopg2.connect(DATABASE_URL_SYNC.replace("postgresql+psycopg2://", "postgresql://"))
    import datetime as _dt
    batch = "desc-" + _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    audited = errors = 0

    def demote(tag_id, name, body, page, category, url, version, sha, found):
        """A summary the audit found wrong is never shown: the page's own words take its place (#453)."""
        checks = {"why": "audit failed", "audit_errors": found, "batch": batch}
        desc = fallback(conn, tag_id, body, page, category, checks)
        if args.dry_run or not desc:
            return desc
        with conn, conn.cursor() as cur:
            cur.execute("SELECT tag_description_write(%s, %s, %s, %s, %s, %s, %s, %s)",
                        (tag_id, desc, "tag_description_write", "excerpt", url, version, sha,
                         json.dumps(checks, ensure_ascii=False)))
        return desc

    if args.recheck_cooc:
        with conn.cursor() as cur:
            cur.execute("""SELECT d.tag_id, n.name, k.name, d.description, e.checks->>'cooccurrence', w.page_name,
                                  w.source_url, w.docs_version, w.body, w.body_sha256
                           FROM tag_description_current d JOIN tag_description_event e ON e.id = d.event_id
                           JOIN tag_name n ON n.tag_id = d.tag_id AND n.ord = 0
                           JOIN tag t ON t.id = d.tag_id JOIN tag_category k ON k.id = t.category_id
                           JOIN tag_docs_source w ON w.tag_id = d.tag_id
                           WHERE d.verification = 'verified' AND e.checks ? 'cooccurrence'""")
            rows = cur.fetchall()
        bad = 0
        for tag_id, name, category, desc, cooc, page, url, version, body, sha in rows:
            found = cooccurrence_errors(re.sub(r"（出典[^）]*）$", "", desc), cooc or "")
            if found:
                bad += 1
                print(json.dumps({"tag": name, "cooccurrence_errors": found}, ensure_ascii=False)[:300], flush=True)
                if not args.dry_run:
                    demote(tag_id, name, body, page, category, url, version, sha, found)
        conn.close()
        print(json.dumps({"batch": batch, "rechecked": len(rows), "demoted": bad}))
        return 0
    if args.audit_existing:
        with conn.cursor() as cur:
            cur.execute(EXISTING, {"limit": args.limit})
            rows = cur.fetchall()
        for tag_id, name, category, desc, page, url, version, body, sha, cooc in rows:
            found = audit(conn, tag_id, name, desc, body, cooc or "", batch=batch, dry_run=args.dry_run)
            if found is None:
                continue
            audited += 1
            errors += bool(found)
            if found:
                demote(tag_id, name, body, page, category, url, version, sha, found)
            print(json.dumps({"tag": name, "audit_errors": found}, ensure_ascii=False)[:400], flush=True)
        conn.close()
        print(json.dumps({"batch": batch, "audited": audited, "audit_errors": errors,
                          "audit_error_rate": round(errors / audited, 3) if audited else None}))
        return 0
    redo: list[str] = []
    if args.count_characters or args.weak_characters:
        with conn.cursor() as cur:
            cur.execute(CHARACTERS)
            chars = cur.fetchall()
        buckets = {"0": 0, "1-2": 0, "3+": 0}
        by_docs = {"0": 0, "1-2": 0, "3+": 0}
        for name, description, has_docs, _ in chars:
            n = len(features(description or ""))
            b = "0" if n == 0 else "1-2" if n < MIN_FEATURES else "3+"
            buckets[b] += 1
            by_docs[b] += bool(has_docs)
            if n < MIN_FEATURES and has_docs:
                redo.append(name)                 # CHARACTERS is ordered by how many posts carry the tag
        print(json.dumps({"characters": len(chars), "things_seen": buckets, "with_docs_source": by_docs}), flush=True)
        if args.count_characters:
            return 0
    with conn.cursor() as cur:
        cur.execute(TARGETS, {"limit": args.limit, "first": list(args.tags), "redo": redo})
        rows = cur.fetchall()
    counts = {"verified": 0, "excerpt": 0, "unverified": 0}
    stop_at = _stop_time(args.stop_at)
    stopped = None
    for tag_id, name, category, page, url, version, body, sha, age_tag in rows:
        if stop_at is not None and _dt.datetime.now() >= stop_at:
            stopped = "stop_at"
            break
        if args.pace:
            from tagger import thermal_pace
            thermal_pace.pace()
        desc, verification, checks, writer = None, None, {}, "tag_description_write"
        if age_tag:
            desc = excerpt(body, page)
            if desc:
                desc = f"{desc} {AGE_NOTE}"
                verification, checks = "excerpt", {"why": "age tag: quoted, never summarised"}
        else:
            try:
                kind = ("character" if category == "character" else
                        "insertion" if is_insertion(category, body) else "other")
                text_ = plain(body)
                cooc, cooc_posts = "", 0
                if kind == "character":
                    first = appearance_section(body)
                    text_ = (first + "\n\n" + text_) if first else text_
                    # owner 12-06: Kura's co-occurrence is material beside the docs (a page about the story says
                    # nothing that can be seen — kitagawa_marin's); the citation says when it was used
                    with conn.cursor() as cur:
                        cooc, cooc_posts = cooccurrence(cur, tag_id)
                out, writer = ask(PROMPT.format(kind_rule=KIND_RULE[kind], tag=name, page=page, body=text_[:3000],
                                                cooc=COOC_RULE.format(lines=cooc) if cooc else ""),
                                  max_tokens=900 if kind == "character" else 500)   # 3+ features, each with its quote
                claims = out.get("claims") or []
                cand, cut = supported(str(out.get("description_ja") or "").strip(), claims, body, cooc)
                why = check(cand, claims, body, category=category, age_tag=False, cooc=cooc)
                used_cooc = bool(cooc) and any(norm(str(c.get("quote") or "")) in norm(cooc)
                                               and norm(str(c.get("quote") or "")) not in norm(plain(body))
                                               for c in claims if c.get("quote"))
                checks = {"claims": claims, "failed": why, **({"cut": cut} if cut else {}),
                          **({"cooccurrence": cooc} if cooc else {}), "batch": batch}
                if not why:
                    desc, verification = cand + source_note(page, cooc_posts, used_cooc), "verified"
            except Exception as e:  # noqa: BLE001 - a failed call falls back like a failed check
                checks = {"failed": [f"model: {type(e).__name__}: {str(e)[:120]}"]}
            if desc is None:
                desc = fallback(conn, tag_id, body, page, category, checks)
                verification = "excerpt" if desc else None
        if desc is None:
            counts["unverified"] += 1
            print(json.dumps({"tag": name, "result": "no usable source", "checks": checks}, ensure_ascii=False)[:400],
                  flush=True)
            continue
        counts[verification] += 1
        print(json.dumps({"tag": name, "verification": verification, "description": desc,
                          **({"failed": checks.get("failed")} if verification == "excerpt" and checks.get("failed") else {})},
                         ensure_ascii=False)[:700], flush=True)
        if args.dry_run:
            continue
        with conn, conn.cursor() as cur:
            cur.execute("SELECT tag_description_write(%s, %s, %s, %s, %s, %s, %s, %s)",
                        (tag_id, desc, writer, verification, url, version, sha, json.dumps(checks, ensure_ascii=False)))
        if verification == "verified":
            found = audit(conn, tag_id, name, desc, body, checks.get("cooccurrence", ""), batch=batch, dry_run=False)
            if found is not None:
                audited += 1
                errors += bool(found)
                if found:
                    counts["verified"] -= 1
                    counts["excerpt"] += 1
                    demote(tag_id, name, body, page, category, url, version, sha, found)
                print(json.dumps({"tag": name, "audit_errors": found}, ensure_ascii=False)[:400], flush=True)
    line = None if args.dry_run else batch_line(conn, batch)
    conn.close()
    print(json.dumps({"batch": batch, **counts, "audited": audited, "audit_errors": errors,
                      "audit_error_rate": round(errors / audited, 3) if audited else None,
                      "considered": len(rows), "stopped": stopped}))
    if line is not None:
        line["stopped"] = stopped
        print(json.dumps(line, ensure_ascii=False), flush=True)
        if args.record:
            out = Path(args.record).expanduser()
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return 0


def _stop_time(hhmm):
    """The next local HH:MM after now (a run started at 01:00 with --stop-at 07:00 stops at 07:00 the same morning)."""
    if not hhmm:
        return None
    import datetime as _dt
    h, m = (int(x) for x in hhmm.split(":"))
    now = _dt.datetime.now()
    at = now.replace(hour=h, minute=m, second=0, microsecond=0)
    return at if at > now else at + _dt.timedelta(days=1)


BATCH_LINE = """
WITH ev AS (SELECT tag_id, kind, verification, checks, id FROM tag_description_event WHERE checks->>'batch' = %(batch)s),
last AS (SELECT DISTINCT ON (tag_id) tag_id, verification FROM ev WHERE kind = 'written' ORDER BY tag_id, id DESC)
SELECT (SELECT count(*) FROM last),
       (SELECT count(*) FROM last WHERE verification = 'verified'),
       (SELECT count(*) FROM last WHERE verification = 'excerpt'),
       (SELECT count(*) FROM ev WHERE kind = 'audited'),
       (SELECT count(*) FROM ev WHERE kind = 'audited' AND NOT coalesce((checks->>'ok')::boolean, true)),
       (SELECT min(at) FROM tag_description_event WHERE checks->>'batch' = %(batch)s),
       (SELECT max(at) FROM tag_description_event WHERE checks->>'batch' = %(batch)s)"""


def batch_line(conn, batch: str) -> dict:
    """The batch's one line, counted from what it left in tag_description_event (the lead 12-07): tags written, how
    each ended (verified / excerpt, after the audit's demotions), audited, audit errors and their rate."""
    with conn.cursor() as cur:
        cur.execute(BATCH_LINE, {"batch": batch})
        tags, verified, excerpt_, audited, wrong, first, last = cur.fetchone()
    return {"batch": batch, "tags": tags, "verified": verified, "excerpt": excerpt_, "audited": audited,
            "audit_errors": wrong, "audit_error_rate": round(wrong / audited, 3) if audited else None,
            "minutes": round((last - first).total_seconds() / 60, 1) if first and last else 0}


if __name__ == "__main__":
    sys.exit(main())
