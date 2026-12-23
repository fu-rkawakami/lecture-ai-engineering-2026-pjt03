"""Restrict model edits to fields named by the validated findings on one draft."""

from collections import Counter
from dataclasses import asdict

from pjt03.common.config import Hold
from pjt03.editorial.checks import ARTICLE_FIELDS, BODY_FIELDS, Article, parse_article
from pjt03.editorial.claims import sentences
from pjt03.editorial.selection import plain

_EDITABLE = (*ARTICLE_FIELDS, *BODY_FIELDS, "related_note")


def fields_for(field, other_findings) -> tuple[str, ...]:
    """Keep the first occurrence of each field. Never truncate a third finding's scope."""
    if type(field) is not str or field not in _EDITABLE or type(other_findings) is not list:
        return ()
    fields = [field]
    for finding in other_findings:
        if type(finding) is not dict:
            return ()
        name = finding.get("field")
        position = finding.get("position")
        if (
            type(name) is not str
            or name not in _EDITABLE
            or type(position) is not int
            or position < 1
        ):
            return ()
        if name not in fields:
            if len(fields) == 2:
                return ()
            fields.append(name)
    return tuple(fields)


def merge_fields(draft: Article, output: dict, field, other_findings) -> dict:
    """Return text only. The caller must revalidate and check the whole merged draft.

    A position identifies a sentence in the *original* field, never a claim ID
    or an offset into the revised text. Multiple claims can flag one sentence.
    """
    targets = fields_for(field, other_findings)
    if not targets or not isinstance(draft, Article) or type(output) is not dict:
        raise Hold()
    prior = asdict(draft)
    if not prior.keys() >= set(targets):
        raise Hold("BAD_REFERENCE")
    if not set(targets) <= output.keys() <= prior.keys():
        raise Hold()
    counts = Counter(part["field"] for part in sentences(draft))
    if any(f["position"] > counts[f["field"]] for f in other_findings):
        raise Hold("BAD_REFERENCE")

    # The generator may return the entire article. Never propagate its edits
    # to unflagged fields, even when the response omits an optional note.
    changes = {name: plain(output[name]) for name in targets}
    if any(prior[name] == text for name, text in changes.items()):
        raise Hold("UNCHANGED")
    merged = prior | changes
    # generated_article can drop malformed notes. A conflict between a new
    # summary and an existing note must not silently delete the existing field.
    parse_article(merged)
    return merged
