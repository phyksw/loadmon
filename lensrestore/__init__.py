import sys

if sys.version_info < (3, 12):
    raise SystemExit("lensrestore: Python 3.12 or newer is needed (this is %d.%d)" % sys.version_info[:2])
