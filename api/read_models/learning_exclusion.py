"""Posts never chosen for learning, kept by triggers when their inputs change (incident #151, 0219).

Inputs: a tag whose tag_policy row says exclude_from_learning (the opt-out tag and every youth tag, owner age-check
ruling rule 5), and membership in a learning-excluded pool (tagger_auto_exclude_pool). not_excluded() reads the set
with one index probe instead of looking the tags up by name per post.
"""
from pathlib import Path

SCHEMA = Path(__file__).with_name("learning_exclusion.sql")
_statements = SCHEMA.read_text().split("-- statement-break")
# The replica needs the published row shapes: tag_policy (created by 0218 there already), its new column, the
# exclusion set and the name rules.
REPLICA_DDL = ";\n".join(s.strip().rstrip(";") for s in _statements[:4]) + ";"
