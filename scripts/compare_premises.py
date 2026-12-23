"""Paired development check. The caller supplies an already selected case and metered I/O.

No network client, answer key, publishing callback or persistent draft cache. Use one
generation, one check per arm and at most one repair per arm. Audit equal texts once.
"""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from pjt03.common.config import Hold, encoded
from pjt03.editorial.bulletin_policy import Treatment, format_for
from pjt03.editorial.checks import read_article
from pjt03.editorial.claims import premise_diagnostic, verify_claims
from pjt03.editorial.paper_pilot import article_selection, inputs, selection_data
from scripts.bulletin_accuracy import audit
from scripts.compare_bulletins import _trial

ARMS = ("current", "candidate")


def _article_request(request, style, *, repair=False):
    """Reproduce the short summary / long detail experiment in both arms."""
    prompt, wire = request
    if style == "paper":
        prompt = prompt.replace("約120字", "60〜90字").replace(
            "各100〜170字、上限300字", "各上限300字"
        )
    elif style in ("standard", "extended"):
        length = "250〜400" if style == "standard" else "500〜800"
        prompt = prompt.replace(f"見出し以外は合計{length}字を目安とする。", "")
    prompt += (
        "\nsummary は60〜90字を目安に結論を先に書く。対象・比較条件・提供段階・考察の前提を落とさず、"
        "字数より正確さを優先する。"
    )
    if style != "brief":
        prompt += (
            "詳細を付ける場合、detail は200〜300字を目安に要約を繰り返さず、出典にある手法・評価条件・"
            "変更点・限界のうち新たな事実を具体的に説明する。example と significance は各100〜150字が目安。"
            "各項目最大300字。根拠が少なければ短くし、推測や言い換えで水増ししない。"
        )
    if len(prompt.encode()) + len(wire) + 512 > (16384 if repair else 8192):
        raise Hold("INPUT_TOO_LARGE")
    return prompt, wire


def _recheck(sel, lines, grant, reply, *, detail_premises):
    """Run another validator over the same verdict without asking the judge again."""
    body = {}
    for line in lines:
        field = line["field"]
        body[field] = body.get(field, "") + line["text"]
    draft = read_article(body)
    try:
        proof = verify_claims(
            draft,
            article_selection(sel, draft),
            (grant,),
            reply,
            detail_premises=detail_premises,
        )
    except Hold as exc:
        diagnostic = premise_diagnostic(exc)
        return dict(reason=exc.reason, category=diagnostic["category"] if diagnostic else None)
    detail_only = sum(
        claim.kind == "inference"
        and not any(proof.claims[j].field == "summary" for j in claim.premise_ids)
        for claim in proof.claims
    )
    return dict(reason="REVIEW_REQUIRED", detail_only=detail_only)


def compare(sel, grant, banned, edition, send):
    """Keep the first draft and its audit fixed. Apply each correction policy independently."""
    product = sel.event.routes == ("bulletin",)
    if not sel.included or (not product and sel.event.routes not in ((), ("arxiv",))):
        raise Hold("PURPOSE_DENIED")
    style = format_for(sel.event.lead.facts) if product else "paper"
    policy = Treatment(adaptive=True, basis=True) if product else None
    request = inputs(
        sel.event,
        "article",
        selection=selection_data(sel),
        daily=True,
        early=True,
        edition=edition,
        treatment=policy,
        detail_premises=True,
    )
    first = send("current_article", _article_request(request, style))

    def trial(arm):
        stages = {}
        results = {}

        def invoke(label, request_for_arm):
            if label == arm + "_article":
                if request_for_arm[1] != request[1]:
                    raise Hold("UNMATCHED_INITIAL")
                return deepcopy(first)
            if label.endswith("_repair_article"):
                request_for_arm = _article_request(request_for_arm, style, repair=True)
            reply = send(label, request_for_arm)
            if label.endswith("_check"):
                phase = "repair" if "_repair_" in label else "initial"
                results[phase] = [
                    _recheck(sel, stages[phase], grant, reply, detail_premises=allow)
                    for allow in (False, True)
                ]
            return reply

        metrics, _ = _trial(
            sel,
            grant,
            banned,
            edition,
            invoke,
            arm,
            policy,
            {},
            on_check=lambda phase, lines: stages.update({phase: lines}),
            detail_premises=arm == "candidate",
        )
        return metrics, stages, results

    with ThreadPoolExecutor(max_workers=2) as pool:
        trials = list(pool.map(trial, ARMS))
    if trials[0][1].get("initial") != trials[1][1].get("initial"):
        raise Hold("UNMATCHED_INITIAL")

    distinct = {}
    for arm, (_, stages, _) in zip(ARMS, trials, strict=True):
        for phase, lines in stages.items():
            distinct.setdefault(encoded(lines), (lines, arm + "_" + phase + "_audit"))

    def grade(pair):
        lines, label = pair
        score = {
            field: sum(len(s["text"]) for s in lines if s["field"] == field)
            for field in ("summary", "detail", "example", "significance")
        }
        try:
            score.update(audit(sel.event.lead.facts, lines, send, label))
        except Hold as exc:
            if exc.reason != "INPUT_TOO_LARGE":
                raise
            score.update(invalid=True, error=exc.reason)
        return score

    with ThreadPoolExecutor(max_workers=3) as pool:
        scores = dict(zip(distinct, pool.map(grade, distinct.values()), strict=True))
    output = dict(style=style)
    for arm, (metrics, stages, checks) in zip(ARMS, trials, strict=True):
        phase = "repair" if metrics["revised"] else "initial"
        output[arm] = dict(
            initial=metrics["initial"],
            final=metrics["final"],
            checks=checks,
            first=scores.get(encoded(stages.get("initial"))),
            last=scores.get(encoded(stages.get(phase))),
        )
    return output
