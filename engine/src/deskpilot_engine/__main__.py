"""Allow running `python -m deskpilot_engine`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
