"""Elevated helper entry point.

This module is imported only for ``--elevation-helper``.  It intentionally does
not import ``desktop.app.window``, ``desktop.app.api`` or pywebview, so the elevated
process never creates a GUI window.
"""

import sys


def main(argv=None):
    from core.platform.elevation_server import main as serve_main
    return serve_main(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
