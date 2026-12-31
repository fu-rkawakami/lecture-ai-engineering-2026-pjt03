"""Labels and fields used to score past source audits."""

ISSUES = ("contradiction", "scope", "unsupported")
LABELS = (*ISSUES, "supported", "comment")
FIELDS = (
    "title",
    "summary",
    "detail",
    "significance",
    "example",
    "explanation",
    "focus",
    "discussion",
    "related_note",
)
