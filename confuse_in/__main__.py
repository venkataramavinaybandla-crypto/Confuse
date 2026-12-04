# Role: Entry point for `python -m confuse_in`, used by the daemon when it spawns Confuse.
# Inputs: sys.argv from the calling shell or terminal adapter.
# Output: Delegates to confuse_in.cli.main and exits with its code.
# Threats: Broken module path when run outside an installed package hides launch failures.
# Stack: sys, confuse_in.cli
import sys

from confuse_in.cli import main

if __name__ == "__main__":
    sys.exit(main())
