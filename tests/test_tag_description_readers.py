"""0280 (owner 12-06 「ここをきちんとしないと事実誤認が広がるぞ」): a tag description is shown to people, never read as a fact
by another part of Kura (captions, LoRA builders, presets, the tagger's learning, age decisions). The modules that read
tag.description are named here; a new reader fails until it is reviewed and added."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READS = re.compile(r"(\bt|\btag)\.description\b|tag_description_(current|event)|description FROM tag\b|, t\.description")
ALLOWED = {
    "api/routers/tags.py": "the tag API: shows it and records a person's edit",
    "api/routers/age.py": "the age queue shows each tag's description",
    "api/services/grouped_review.py": "the review screen shows it",
    "api/routers/human_review.py": "the review page shows the tag's description",
    "scripts/tag_desc_reconciler.py": "retired (refuses to run)",
    "api/alembic/versions/0277_tagger_review_need.py": "the review gate: described or not",
    "api/alembic/versions/0280_tag_description_provenance.py": "the provenance schema",
    "api/alembic/versions/0284_tagger_found_error.py": "tagger_review_need's described gate, as 0280 (the found errors join the view)",
    "api/alembic/versions/0293_review_need_quality.py": "tagger_review_need's described gate, as 0280 (the quality needs join the view)",
    "scripts/tag_docs_fetch.py": "marks a description stale when its source changed",
    "scripts/tag_description_write.py": "the writer",
    "scripts/apply_tag_descriptions.py": "retired (refuses to run)",
}


def test_only_the_display_and_the_gate_read_descriptions():
    files = subprocess.run(["git", "ls-files", "*.py"], cwd=ROOT, capture_output=True, text=True).stdout.split()
    readers = set()
    for f in files:
        if f.startswith(("tests/", "replication/")) or "/legacy/" in f:   # replication only names the tables
            continue
        if READS.search((ROOT / f).read_text(errors="replace")):
            readers.add(f)
    assert readers <= set(ALLOWED), f"a new reader of tag descriptions: {sorted(readers - set(ALLOWED))}"
