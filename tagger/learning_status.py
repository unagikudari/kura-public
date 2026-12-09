"""Moved to api/tagger_core/learning_status.py (the core reads the progress hint; it never imports the tagger package —
release gate G7). Kept so tagger modules import it as before."""
from api.tagger_core.learning_status import STATES, path, read, write  # noqa: F401
