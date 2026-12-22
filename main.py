"""Backwards-compatible entry point (ScrumBot v3).

Prefer the ``scrumbot`` CLI (``scrumbot run``, ``scrumbot mcp``, ``scrumbot chat``).
The old flags still work:

    python main.py --mode discord   # == scrumbot run
    python main.py --mode mcp       # == scrumbot mcp
    python main.py --mode both      # == scrumbot run --mcp
"""
from __future__ import annotations

import argparse

from scrumbot.cli import main as cli_main


def main() -> int:
    parser = argparse.ArgumentParser(description="ScrumBot (legacy entry point)")
    parser.add_argument("--mode", choices=["discord", "mcp", "both"], default="discord")
    mode = parser.parse_args().mode
    argv = {"discord": ["run"], "mcp": ["mcp"], "both": ["run", "--mcp"]}[mode]
    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
