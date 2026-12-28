#!/usr/bin/env python3
"""Compatibility launcher for existing headless installations."""
from veil_studio.cli import main

if __name__ == "__main__":
    main(default_server=True)
else:
    from veil_studio.server import create_server
