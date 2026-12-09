"""Which post_tag rows may teach the tagger (#584, the lead 12-07).

A tag the source site declared (origin 'source_declaration', e.g. a page's own "AI-generated" flag) is a fact about the
page, not a person's or the tagger's reading of the image: it is never a tagger positive, never a negative by its
absence, and never part of the tagger's production frame. Every reader that takes a post_tag row as a label uses this
one predicate."""
from __future__ import annotations

DECLARED = "source_declaration"


def teaches(alias: str) -> str:
    """SQL: the post_tag row aliased ``alias`` may count as a label (it is not a source's declaration)."""
    return f"{alias}.origin IS DISTINCT FROM '{DECLARED}'"
