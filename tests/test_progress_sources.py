"""Break down Hub leads while keeping the original totals and IDs private."""

from copy import deepcopy
from datetime import date

from pjt03.operations.candidate_view import progress


def test_hub_initial_selection_keeps_only_counts():
    def candidate(i, org, reason="EVIDENCE_REQUIRED", **kwargs):
        name = f"{org}/fictional-model-{i}"
        return dict(
            id=str(i),
            routes=["hf_hub"],
            title=name,
            url="https://huggingface.co/" + name,
            verified=False,
            reason=reason,
            **kwargs,
        )

    items = [
        candidate(1, "apple"),
        candidate(2, "apple", first_seen=True),
        candidate(3, "apple-other", first_seen=True),
        candidate(4, "apple", "AUTO_LIMIT", first_seen=True),
        candidate(5, "apple", "PERMISSION_DENIED", first_seen=True),
        dict(candidate(6, "apple", first_seen=True), routes=["web_search"]),
        dict(candidate(7, "apple", first_seen=True), url="https://example.invalid/test"),
    ]
    board = dict(view=dict(day="2026-12-20", items=items, total=len(items)))
    snapshot = deepcopy(board)
    result = progress(board, [], set(), set(), set())
    assert board == snapshot
    assert result["merged"] == 7
    assert result["reasons"] == {
        "Hub・既出または初検出の対象外": 1,
        "Hub・登録企業の新着を確認": 1,
        "Hub・その他の新着を確認": 2,
        "自動照合の取得先上限": 1,
        "利用許可・資料の確認待ち": 2,
    }
    assert "fictional" not in repr(result)


def test_reference_requires_exact_hub_pair_and_grants_nothing(monkeypatch):
    from pjt03.discovery import publishers
    from pjt03.operations import candidate_view

    name = "apple/fictional-demo"
    url = "https://huggingface.co/" + name
    reference = "https://example.org/feature/"
    monkeypatch.setitem(publishers.REFERENCE_PAGES, name, reference)
    item = dict(
        id="sample",
        title=name,
        url=url,
        verified=False,
        reason="EVIDENCE_REQUIRED",
        routes=["hf_hub"],
    )
    for patch in (
        dict(url=url + "-alt"),
        dict(title=name + "x"),
        dict(routes=["web_search"]),
        dict(verified=True),
        dict(reason="PERMISSION_DENIED"),
    ):
        assert publishers.reference_page(dict(item, **patch)) is None
    report = dict(items=[item], can_draft=False, can_register=False)
    candidate_view.present(report, {}, {"purpose": "daily"}, date(2027, 2, 8))
    assert report["items"] == [dict(item, publisher_reference=reference, hub_publisher="Apple")]
    assert "publisher_reference" not in item
