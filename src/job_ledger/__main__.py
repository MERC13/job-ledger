"""Entry point for ``python -m job_ledger``."""

import sys

from job_ledger.cli import main

if __name__ == "__main__":
    sys.exit(main())
