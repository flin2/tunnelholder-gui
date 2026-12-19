"""Desktop interface for TunnelHolder."""

from collections.abc import Sequence

__version__ = "0.1.2"


def main(argv: Sequence[str] | None = None) -> int:
    from .app import main as run

    return run(argv)
