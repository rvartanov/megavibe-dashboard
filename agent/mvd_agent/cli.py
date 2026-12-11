"""The ``mvd-agent`` command. Only ``--version`` so far."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from mvd_agent import __version__


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mvd-agent")
    parser.add_argument("--version", action="version", version=f"mvd-agent {__version__}")
    parser.parse_args(argv)
    parser.print_help()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
