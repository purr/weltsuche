"""`python -m weltsuche`: the command line and the mcp server, see app.py."""

import sys

from . import boot


def main():
    boot.start(sys.argv[1:])
    # imported after boot started: for `serve`, boot answers the client's first requests while this import runs
    from .app import run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
