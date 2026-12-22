"""Two-pass operator assessment of archived development inputs. No model calls."""

from collections import Counter

from pjt03.common.config import digest, encoded
from pjt03.editorial.checks import copied
from pjt03.editorial.saved_papers import check_draft, checked_rows
from pjt03.editorial.selection import LECTURES, select
from pjt03.evaluation import integer, ratio, require, text


def review(batch, report):
    require(report["result"] == "FINISHED")
    pairs = checked_rows(batch, report)
    # Bind labels to the original sources, predictions and the displayed lecture catalog.
    version = digest(encoded(["dev-review-v1", batch, report, LECTURES]))
    sources = {}
    drafts = {}
    predictions = {}
    for event, row in sorted(pairs, key=lambda pair: pair[0].event_id):
        story = event.lead
        key = digest(encoded([version, event.event_id]))
        sources[key] = dict(title=story.title, facts=story.facts)
        if "selection" in row:
            predictions[key] = select(event, row["selection"], archived=True).primary
        if row["status"] == "DRAFT":
            paper = check_draft(event, row, report["policy"])
            drafts[key] = dict(
                summary=paper.article.summary,
                explanation=paper.article.explanation,
                focus=paper.article.focus,
                discussion=paper.article.discussion,
            )
    return dict(version=version, sources=sources, drafts=drafts), predictions


def check_lectures(form, labels):
    require(labels.keys() == form["sources"].keys())
    for row in labels.values():
        require(row.keys() == {"primary", "reason"})
        text(row["reason"])
        expected = integer(row["primary"])
        require(expected == 0 or str(expected) in LECTURES)


def quality(batch, report, answers=None):
    form, predictions = review(batch, report)
    drafts = form["drafts"]
    result = dict(
        mode="development_only",
        inputs=len(form["sources"]),
        classified=len(predictions),
        drafts=len(drafts),
        unclassified=len(form["sources"]) - len(predictions),
        copy_alerts=sum(
            copied("\n".join(form["sources"][k]["facts"]), "\n".join(v.values()))
            for k, v in drafts.items()
        ),
        lengths={
            field: sorted(len(r[field]) for r in drafts.values())
            for field in ("summary", "explanation")
        },
        human=None,
    )
    if answers is None:
        return result
    require(
        answers.keys() == {"version", "lectures", "accuracy"}
        and answers["version"] == form["version"]
    )
    labels = answers["lectures"]
    scores = answers["accuracy"]
    check_lectures(form, labels)
    require(scores.keys() == drafts.keys())
    counts = Counter()
    for key, row in labels.items():
        expected = row["primary"]
        if expected:
            counts["related"] += 1
            counts["hit"] += predictions.get(key) == expected
        else:
            counts["excluded"] += 1
            counts["false_accept"] += predictions.get(key) is not None
            counts["unknown_out"] += key not in predictions
    errors = Counter()
    for row in scores.values():
        require(row.keys() == {"summary", "explanation", "reason"})
        text(row["reason"])
        for field in ("summary", "explanation"):
            label = row[field]
            require(label in ("supported", "error", "uncertain"))
            errors[label] += 1
        counts["accurate"] += row["summary"] == row["explanation"] == "supported"
    result["human"] = dict(
        lecture=ratio(counts["hit"], counts["related"]),
        false_accept=ratio(counts["false_accept"], counts["excluded"]),
        undecided_out=counts["unknown_out"],
        correct_drafts=ratio(counts["accurate"], len(drafts)),
        fields={k: errors[k] for k in ("supported", "error", "uncertain")},
    )
    return result
