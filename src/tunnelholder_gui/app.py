"""Command-line entry point for the desktop application."""

import argparse
import sys
from collections.abc import Sequence

from . import __version__


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="th-gui", description="Desktop interface for TunnelHolder."
    )
    parser.add_argument(
        "--version", action="version", version=f"tunnelholder-gui {__version__}"
    )
    parser.add_argument("--check", action="store_true", help="Check the desktop setup")
    try:
        args = parser.parse_args(argv)
    except SystemExit as result:
        return result.code

    if args.check:
        try:
            from .check import main as check
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.check":
                raise
            print("not implemented yet (desktop/check)", file=sys.stderr)
            return 1
        return check()

    try:
        from .ui.main import run
    except ModuleNotFoundError as exc:
        if exc.name not in {f"{__package__}.ui", f"{__package__}.ui.main"}:
            raise
        print("not implemented yet (desktop/window)", file=sys.stderr)
        return 1
    return run()
