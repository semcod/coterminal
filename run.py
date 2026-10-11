#!/usr/bin/env python3
import sys
from pathlib import Path

# Ensure src/ is on sys.path for direct execution without pip install
src_dir = Path(__file__).parent / "src"
if src_dir.is_dir() and str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from terminal_reply_agent.cli import main

if __name__ == "__main__":
    sys.exit(main())
