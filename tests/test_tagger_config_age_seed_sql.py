"""scripts/sql/tagger_config_age_seed.sql seeds exactly migration 0275's seven tagger_config keys, idempotently, as the
role the governed table accepts (the lead 12-06: the values live in the database)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


# keys an extension reads (the LoRA teacher gate, #568); its own default is the same value until the seed runs
EXTENSION_KEYS = {"gate_age_questions_per_day": 100, "gate_age_open_cap": 150}


def test_the_seed_holds_0275s_keys_and_values():
    pytest.importorskip("alembic")
    spec = importlib.util.spec_from_file_location("m0275", ROOT / "api/alembic/versions/0275_age_tag_score.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sql = (ROOT / "scripts/sql/tagger_config_age_seed.sql").read_text()
    seeded = dict(re.findall(r"\('([a-z_]+)', ([0-9.]+),", sql))
    # 0275's keys, and the review refill's daily caps (#465) — each with the value its code uses until the seed runs
    from api.tagger_core.review_refill import DAILY_KEYS
    from api.services.lifecycle_health import LEARNING_ALARM_KEYS
    from tagger.dedicated_protocol import OPERATING_KEYS
    assert seeded == {**{k: str(v) for k, v, _ in m.CONFIG}, **{k: str(v) for k, v in DAILY_KEYS.items()},
                      **{k: str(v) for k, v in LEARNING_ALARM_KEYS.items()},
                      **{k: str(v) for k, v in OPERATING_KEYS.items()},
                      **{k: str(v) for k, v in EXTENSION_KEYS.items()}}
    assert "ON CONFLICT (key) DO NOTHING" in sql and "SET LOCAL ROLE kura_reconciler" in sql
