"""N02 development pairs. Use PYTHONPATH to select an archived or current implementation."""

import json
from pathlib import Path

from pjt03.editorial.checks import unmatched_facts

PAIRS = Path(__file__).resolve().parents[1] / "tests/fixtures/news/calendar-pairs.json"


def compare():
    pairs = json.loads(PAIRS.read_text(encoding="utf-8"))
    false_holds, misses = [], []
    for label, basis, supported, changed in pairs:
        if unmatched_facts(supported, basis):
            false_holds.append(label)
        if not unmatched_facts(changed, basis):
            misses.append(label)
    return dict(pairs=len(pairs), false_holds=false_holds, misses=misses)


if __name__ == "__main__":
    print(json.dumps(compare(), indent=2))
