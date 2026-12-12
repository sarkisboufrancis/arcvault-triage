"""Convenience launcher: `python triage.py watch` (works on Windows/macOS/Linux, no install)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from arcvault.__main__ import main  # noqa: E402

if __name__ == "__main__":
    main()
