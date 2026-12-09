"""The learning exclusion's name rules are the same names the code lists (owner age-check ruling, rule 5)."""
import re

from api.read_models.learning_exclusion import SCHEMA
from api.tagger_core.post_exclusion import EXCLUDING_TAGS


def test_seeded_name_rules_match_the_excluding_tags():
    seeded = re.search(r"unnest\(ARRAY\[(.*?)\]\)", SCHEMA.read_text(), re.S).group(1)
    assert set(re.findall(r"'([^']+)'", seeded)) == set(EXCLUDING_TAGS)
