"""Run only the agreed receiver scope: python test/run_flow_receive_tests.py."""
from pathlib import Path
import sys
import unittest


def main():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    directory = Path(__file__).resolve().parent / "flow_receive"
    pattern = "test_*.py"
    if sys.argv[1:] == ["--core"]:
        pattern = "test_[bsw]*.py"  # buffer, stream, window; lifecycle is supplemental.
    elif sys.argv[1:]:
        raise SystemExit("Usage: python test/run_flow_receive_tests.py [--core]")
    suite = unittest.defaultTestLoader.discover(str(directory), pattern=pattern)
    result = unittest.TextTestRunner(verbosity=2, buffer=True).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
