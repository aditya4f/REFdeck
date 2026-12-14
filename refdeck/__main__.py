"""Allow ``python -m refdeck`` as an equivalent of the ``refdeck`` command."""

import sys

from refdeck.cli import main

if __name__ == "__main__":
    sys.exit(main())
