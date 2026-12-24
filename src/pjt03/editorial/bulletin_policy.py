"""Independent article, revision and judge treatments for licensed official updates."""

import re
from dataclasses import dataclass

from pjt03.common.config import Hold
from pjt03.editorial.checks import BODY_FIELDS, read_article
from pjt03.editorial.field_repair import fields_for, merge_fields
from pjt03.editorial.selection import ROOT, fold

PROMPTS = ROOT / "prompts"
SPLIT_POLICY = "bulletin-split-detail-v2"


def uses_detail(rights):
    """The frozen receipt, not the current date, selects the premise rule."""
    return "bulletin" in rights and rights.get("draft_policy") == SPLIT_POLICY


@dataclass(frozen=True)
class Treatment:
    adaptive: bool = False
    basis: bool = False
    partial: bool = False
    judge: bool = False
    split_detail: bool = False


def format_for(facts):
    """Ignore the label. Require both length and several statements for a long article."""
    text = " ".join(facts[1:]).strip()
    count = len(re.split(r"(?<=[.!?。！？])\s+(?=[A-Z0-9一-龯ぁ-んァ-ヶ])", text))
    if count < 2 or len(text) < 260:
        return "brief"
    return "extended" if count >= 5 and len(text) >= 850 else "standard"


def _brief(facts, treatment):
    # A single source paragraph can list several independent product changes.
    if treatment.split_detail:
        return len(" ".join(facts[1:]).strip()) < 260
    return format_for(facts) == "brief"


def check_detail(output):
    if not isinstance(output, dict) or "detail" not in output:
        return  # Existing schema checks handle malformed outputs and short bulletins.
    summary, detail = output.get("summary"), output["detail"]
    if not isinstance(detail, str) or not isinstance(summary, str):
        raise Hold("INVALID_OUTPUT")
    short, long = ("".join(fold(x).split()) for x in (summary, detail))
    if len(long) <= len(short) or short.rstrip("。！？") in long:
        raise Hold("DETAIL_NOT_DISTINCT")


def targets(repair):
    if not repair:
        return ()
    feedback = repair["feedback"]
    if feedback["reason"] not in {
        "PREMISE_REQUIRED",
        "EVIDENCE_REQUIRED",
        "INVALID_INFERENCE",
        "CONTRADICTION",
    }:
        return ()
    names = fields_for(feedback["field"], repair.get("other_findings", []))
    # Rewriting the summary may invalidate the premises of every inference.
    return () if "summary" in names else names


def apply_policy(prompt, stage, treatment, event, fields, *, detail_premises=False):
    if event.routes != ("bulletin",):
        raise Hold("PURPOSE_DENIED")
    if treatment.split_detail and not (detail_premises and treatment.adaptive):
        raise Hold("PURPOSE_DENIED")
    if stage == "check" and treatment.judge:
        return prompt + "\n" + (PROMPTS / "bulletin-judge.txt").read_text(encoding="utf-8")
    if stage != "article":
        return prompt
    if treatment.adaptive:
        style = format_for(event.lead.facts)
        prompt = (PROMPTS / "bulletin-article.txt").read_text(encoding="utf-8")
        brief = _brief(event.lead.facts, treatment)
        if brief:
            prompt += "速報。title、summary、explanation、focus、discussion の5項目のみ。見出し以外は合計100〜200字を目安に各1文。"
        elif treatment.split_detail:
            prompt += "\n" + (PROMPTS / "bulletin-detail.txt").read_text(encoding="utf-8")
        else:
            length = "250〜400" if style == "standard" else "500〜800"
            prompt += f"上記5項目に detail（変更点の事実）、significance（判断への影響）、example（仮に〜なら、で始める仮想例）を加える。見出し以外は合計{length}字を目安とする。根拠不足時は3項目すべて省略し、水増ししない。"
        grounding = (
            "release-grounding-detail" if detail_premises and not brief else "release-grounding"
        )
        for name in (grounding, "release"):
            prompt += "\n" + (PROMPTS / f"{name}.txt").read_text(encoding="utf-8")
        if "repair_request" in fields and not fields["repair_request"].get("allow_brief"):
            prompt += "\n修正時は元の原稿と同じ項目構成を維持する。"
    if treatment.basis:
        prompt += "\n" + (PROMPTS / "bulletin-basis.txt").read_text(encoding="utf-8")
    return prompt


def article_output(output, treatment, event, repair):
    if event.routes != ("bulletin",) or type(output) is not dict:
        raise Hold("INVALID_OUTPUT")
    if treatment.basis:
        if set(output) != {"basis", "draft"} or type(output["draft"]) is not dict:
            raise Hold("INVALID_BASIS")
        basis = output["basis"]
        facts = event.lead.facts
        if type(basis) is not list or not 1 <= len(basis) <= 4:
            raise Hold("INVALID_BASIS")
        for entry in basis:
            if type(entry) is not dict or set(entry) != {"ref", "quote"}:
                raise Hold("INVALID_BASIS")
            ref, quote = entry["ref"], entry["quote"]
            if (
                type(ref) is not int
                or not 0 < ref < len(facts)
                or type(quote) is not str
                or not 8 <= len(quote.strip()) <= len(quote) <= 400
                or quote not in facts[ref]
            ):
                raise Hold("INVALID_BASIS")
        output = output["draft"]
    if treatment.partial and targets(repair):
        output = merge_fields(
            read_article(repair["previous"]),
            output,
            repair["feedback"]["field"],
            repair.get("other_findings", []),
        )
    if (
        treatment.adaptive
        and _brief(event.lead.facts, treatment)
        and set(output).intersection(BODY_FIELDS)
    ):
        raise Hold("INVALID_OUTPUT")
    if treatment.split_detail:
        check_detail(output)
    return output
