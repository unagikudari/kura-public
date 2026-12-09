"""Moved to api/node_declaration.py (the core reads it too, and the core never imports the tagger package —
release gate G7, tests/test_tagging_is_an_optional_capability.py). Kept so tagger modules import it as before."""
from api.node_declaration import ENV, load, path  # noqa: F401
