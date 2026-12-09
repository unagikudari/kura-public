"""The review refill's connected groups (core) and the learning protocol's (tagger) agree — two copies of one small
algorithm, kept because the core never imports the tagger package (release gate G7)."""
import random

from api.tagger_core.review_refill import connected_groups as core
from tagger.dedicated_protocol import connected_groups as learning


def test_the_two_union_finds_agree():
    rnd = random.Random(5)
    for _ in range(50):
        nodes = list(range(rnd.randint(1, 40)))
        edges = [(rnd.choice(nodes), rnd.choice(nodes)) for _ in range(rnd.randint(0, 60))]
        assert core(nodes, edges) == learning(nodes, edges)
