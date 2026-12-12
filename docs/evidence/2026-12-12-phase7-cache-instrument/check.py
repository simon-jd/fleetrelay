from pathlib import Path
import sys
directory = Path(__file__).resolve().parent
sys.path.insert(0, str(directory.parents[2] / "java" / "perf"))
from cachereads_selftest import check
check(directory)
