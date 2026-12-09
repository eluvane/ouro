#!/usr/bin/env python3
"""Compatibility entry point for Anvil."""

if __package__:
    from .anvil import main
else:
    from anvil import main


if __name__ == "__main__":
    raise SystemExit(main())
