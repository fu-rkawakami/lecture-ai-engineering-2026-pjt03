import unittest

from pjt03.daily.pipeline import premise_summary, validation_counts, validation_text

ITEMS = ("explanation", "focus", "discussion", "significance", "example", "related_note")
COMMON = ("MISSING_PREMISE", "INFERENCE_REFERENCE", "NO_SUMMARY_REFERENCE", "NO_BODY_REFERENCE")
CATEGORIES = (*COMMON, "NOTE_AS_FACT", "JUDGE_PREMISE")
VALIDATION = {(f, c) for f in ITEMS for c in COMMON} | {("related_note", "NOTE_AS_FACT")}
VALID = {("validation", f, c) for f, c in VALIDATION} | {
    ("judge", f, "JUDGE_PREMISE") for f in ITEMS
}
SECRET = "SECRET_MODEL_TEXT"
GOOD = {"field": "explanation", "category": "MISSING_PREMISE"}
BROKEN = (
    None,
    [],
    SECRET,
    {},
    {"field": "explanation"},
    {"category": "MISSING_PREMISE"},
    {**GOOD, "text": SECRET},
    {**GOOD, "field": SECRET},
    {**GOOD, "category": SECRET},
    {**GOOD, "field": []},
    {**GOOD, "category": {}},
)


def row(**changes):
    return {
        "event_id": "event",
        "status": "HELD",
        "selection": True,
        "check_origin": "validation",
        "reason": "PREMISE_REQUIRED",
        **changes,
    }


class PremiseSummaryTest(unittest.TestCase):
    def test_all_combinations(self):
        for origin in ("validation", "judge"):
            for field in ITEMS:
                for category in CATEGORIES:
                    with self.subTest(origin=origin, field=field, category=category):
                        result = premise_summary(
                            "PREMISE_REQUIRED", origin, {"field": field, "category": category}
                        )
                        if (origin, field, category) not in VALID:
                            self.assertIsNone(result)
                            continue
                        self.assertIsInstance(result, str)
                        self.assertTrue(result)
                        if field == "explanation":
                            self.assertIn("解説", result)
                        if field == "related_note":
                            self.assertIn("関連講義", result)

    def test_unsafe_input(self):
        for value in (None, 1, [], {}, SECRET):
            with self.subTest(value=value):
                self.assertIsNone(premise_summary(value, "validation", GOOD))
                self.assertIsNone(premise_summary("PREMISE_REQUIRED", value, GOOD))
        for diagnostic in BROKEN:
            for origin in ("validation", "judge"):
                with self.subTest(origin=origin, diagnostic=diagnostic):
                    self.assertIsNone(premise_summary("PREMISE_REQUIRED", origin, diagnostic))


class PremiseCountsTest(unittest.TestCase):
    def test_valid_diagnostics_are_subdivided(self):
        for field, category in VALIDATION:
            with self.subTest(field=field, category=category):
                check = {"field": field, "category": category}
                counts = validation_counts([row(premise_check=check)] * 2, set())
                self.assertNotIn("PREMISE_REQUIRED", counts)
                self.assertEqual(list(counts.values()), [2])
                text = validation_text(counts, 2)
                self.assertIsNotNone(text)
                self.assertIn("2件", text)
                if field == "explanation":
                    self.assertIn("解説", text)
                if field == "related_note":
                    self.assertIn("関連講義", text)

    def test_fields_are_counted_separately(self):
        rows = [row(premise_check={**GOOD, "field": field}) for field in ITEMS]
        counts = validation_counts(rows, set())
        self.assertEqual(sorted(counts.values()), [1] * len(ITEMS))
        text = validation_text(counts, len(ITEMS))
        self.assertIsNotNone(text)
        self.assertIn("解説", text)
        self.assertIn("関連講義", text)

    def test_missing_or_invalid_diagnostic_keeps_old_category(self):
        invalid = (
            *BROKEN,
            {"field": "focus", "category": "NOTE_AS_FACT"},
            {"field": "focus", "category": "JUDGE_PREMISE"},
        )
        rows = [row(), *(row(premise_check=value) for value in invalid)]
        counts = validation_counts(rows, set())
        self.assertEqual(counts, {"PREMISE_REQUIRED": len(rows)})
        text = validation_text(counts, len(rows))
        self.assertIsNotNone(text)
        self.assertNotIn(SECRET, text)

    def test_unrelated_rows_are_not_subdivided(self):
        other = row(reason="NUMBER_MISMATCH", premise_check=GOOD)
        self.assertEqual(validation_counts([other], set()), {"NUMBER_MISMATCH": 1})
        excluded = [
            row(check_origin="judge", premise_check={**GOOD, "category": "JUDGE_PREMISE"}),
            row(status="DRAFT", premise_check=GOOD),
            row(status="DEFERRED", premise_check=GOOD),
        ]
        self.assertEqual(validation_counts(excluded, set()), {})
