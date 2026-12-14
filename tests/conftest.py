# -*- coding: utf-8 -*-
"""Every test job starts without the program's example photos (a job without its own photos would take them); the tests of those
photos turn them on themselves."""
import os

os.environ.setdefault("LENSRESTORE_EXAMPLE_PICTURES", "0")
