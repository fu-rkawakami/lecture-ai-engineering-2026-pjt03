"""The isolated trial changes notation, not the daily validator or the corpus."""

import pytest

from pjt03.editorial.checks import unmatched_facts
from scripts.check_number_notation import PAIRS, measure, probe


@pytest.mark.parametrize("pair", [p for p in PAIRS if p.kind in ("range", "sign")])
def test_notation_probe_preserves_value_and_sign(pair):
    basis = probe(pair.source)
    assert not unmatched_facts(probe(pair.faithful), basis)
    assert unmatched_facts(probe(pair.changed), basis)


@pytest.mark.parametrize("text", ["0.40--−0.62", "−0.23", "$-$0.45", "81--92%", "-0.01"])
def test_normalization_is_idempotent(text):
    assert probe(probe(text)) == probe(text)


def test_compare_never_changes_daily_checks_or_count_examples():
    baseline = measure()
    candidate = measure(probe)
    assert measure() == baseline
    assert sum(baseline[k, "pairs"] for k in {p.kind for p in PAIRS}) == len(PAIRS)
    for key in baseline:
        if key[0] not in ("range", "sign"):
            assert candidate[key] == baseline[key]
    assert all(p.faithful != p.changed for p in PAIRS)
