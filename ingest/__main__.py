"""``python -m ingest``: ingest one session from its upload metadata."""

import sys

from ingest.pipeline import main

sys.exit(main())
