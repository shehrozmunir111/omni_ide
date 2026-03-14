"""
launch.py — OMNI-IDE v2
Self-healing entry point. Run this file to start the IDE.

  python launch.py

The bootstrapper will:
  1. Detect and auto-install any missing / outdated packages
  2. Install the global crash handler
  3. Show a splash screen while loading
  4. Hand control to main.run_app()
"""

import sys
from pathlib import Path

# Ensure project root is on sys.path
sys.path.insert(0, str(Path(__file__).parent))

from core.bootstrapper import bootstrap_and_launch

def _main(splash=None):
    from main import run_app
    run_app(splash=splash)

if __name__ == "__main__":
    bootstrap_and_launch(_main)
