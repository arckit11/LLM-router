import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# The app, and the SDK it shares the price table with.
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "sdk")]
