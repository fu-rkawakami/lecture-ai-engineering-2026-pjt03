import copy
import socket
import urllib.request

import pytest

from pjt03.discovery.suggestions import prioritize


def _make_item(
    item_id,
    title,
    route,
    url=None,
    reviewable=True,
    verified=False,
    reason="EVIDENCE_REQUIRED",
    **extra,
):
    if url is None:
        if route == "hf_hub":
            url = f"https://huggingface.co/{title}"
        else:
            url = f"https://example.com/{item_id}"
    item = {
        "id": item_id,
        "title": title,
        "routes": [route],
        "url": url,
        "reviewable": reviewable,
        "verified": verified,
        "reason": reason,
    }
    item.update(extra)
    return item


def _by_id(items):
    return {item["id"]: item for item in items}


def _is_valid_priority(value):
    return isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 3


def test_groups_matching_web_search_and_hf_hub():
    items = [
        _make_item(
            "web-1", "Acme launches Alpha-2.1", "web_search", "https://example.com/acme-alpha-2-1"
        ),
        _make_item("hub-1", "Acme/Alpha-2.1", "hf_hub", "https://huggingface.co/Acme/Alpha-2.1"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == 2
    assert _is_valid_priority(indexed["web-1"].get("priority"))
    assert indexed["web-1"]["priority"] == indexed["hub-1"].get("priority")


def test_rejects_grouping_nonmatching_org():
    items = [
        _make_item("web-acme", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-acme", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("hub-beta", "BetaCorp/Alpha-2.1", "hf_hub"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == 3
    assert _is_valid_priority(indexed["web-acme"].get("priority"))
    assert indexed["web-acme"]["priority"] == indexed["hub-acme"].get("priority")
    assert indexed["hub-beta"].get("priority") != indexed["web-acme"]["priority"]


@pytest.mark.parametrize(
    "other_title",
    [
        "Acme/Alpha-2.0",
        "Acme/Alpha-2.2",
        "Acme/Alpha-3.0",
        "Acme/Alpha-2.10",
    ],
)
def test_rejects_grouping_nonmatching_version(other_title):
    items = [
        _make_item("web-acme", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-acme", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("hub-other-ver", other_title, "hf_hub"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == 3
    assert _is_valid_priority(indexed["web-acme"].get("priority"))
    assert indexed["web-acme"]["priority"] == indexed["hub-acme"].get("priority")
    assert indexed["hub-other-ver"].get("priority") != indexed["web-acme"]["priority"]


@pytest.mark.parametrize(
    "derivative_title",
    [
        "Acme/Alpha-2.1-GGUF",
        "Acme/Alpha-2.1-AWQ",
        "Acme/Alpha-2.1-GPTQ",
        "Acme/Alpha-2.1-Instruct",
        "Acme/Alpha-2.1-fp8",
    ],
)
def test_rejects_grouping_derivatives(derivative_title):
    items = [
        _make_item("web-acme", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-acme", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("hub-deriv", derivative_title, "hf_hub"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == 3
    assert _is_valid_priority(indexed["web-acme"].get("priority"))
    assert indexed["web-acme"]["priority"] == indexed["hub-acme"].get("priority")
    assert indexed["hub-deriv"].get("priority") != indexed["web-acme"]["priority"]


def test_web_search_does_not_group_with_only_gguf_derivative():
    items = [
        _make_item("web-acme", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-gguf", "Acme/Alpha-2.1-GGUF", "hf_hub"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == 2
    assert _is_valid_priority(indexed["web-acme"].get("priority"))
    assert indexed["hub-gguf"].get("priority") != indexed["web-acme"]["priority"]


def test_returns_copies_without_mutating_inputs():
    items = [
        _make_item("web-1", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-1", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("hub-2", "BetaCorp/Nova-1.0", "hf_hub"),
    ]
    excluded = {"hub-2"}
    original_items = copy.deepcopy(items)
    original_excluded = set(excluded)
    original_ids = {id(item) for item in items}

    out = prioritize(items, excluded)

    assert items == original_items
    assert excluded == original_excluded
    assert len(out) == len(items)
    assert all(id(item) not in original_ids for item in out)

    indexed = _by_id(out)
    for orig in original_items:
        for key, value in orig.items():
            assert indexed[orig["id"]][key] == value

    out[0]["title"] = "MUTATED"
    out[0]["priority"] = 999
    assert items == original_items


def test_excluded_verified_nonreviewable_get_no_priority_and_keep_slots():
    items = [
        _make_item("ex-1", "Excluded/Model-1.0", "hf_hub"),
        _make_item("ver-1", "Verified/Model-1.0", "hf_hub", verified=True),
        _make_item("nonrev-1", "Locked/Model-1.0", "hf_hub", reviewable=False),
        _make_item("ok-1", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("ok-2", "BetaCorp/Nova-1.0", "hf_hub"),
        _make_item("ok-3", "GammaLabs/Orion-3.0", "hf_hub"),
    ]
    excluded = {"ex-1"}

    out = prioritize(items, excluded)
    indexed = _by_id(out)

    assert len(out) == len(items)
    assert set(indexed) == {item["id"] for item in items}

    assert indexed["ex-1"].get("priority") is None
    assert indexed["ver-1"].get("priority") is None
    assert indexed["nonrev-1"].get("priority") is None

    eligible_priorities = {indexed[cid].get("priority") for cid in ("ok-1", "ok-2", "ok-3")}
    assert eligible_priorities == {1, 2, 3}


def test_excluded_pair_member_does_not_drop_eligible_member():
    items = [
        _make_item("web-1", "Acme launches Alpha-2.1", "web_search"),
        _make_item("hub-1", "Acme/Alpha-2.1", "hf_hub"),
    ]

    out = prioritize(items, {"hub-1"})
    indexed = _by_id(out)

    assert len(out) == 2
    assert _is_valid_priority(indexed["web-1"].get("priority"))
    assert indexed["hub-1"].get("priority") is None


def test_max_three_groups_allows_more_than_three_items_with_no_loss():
    items = [
        _make_item("g1-web", "Acme launches Alpha-2.1", "web_search"),
        _make_item("g1-hub", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("g2-hub", "BetaCorp/Nova-1.0", "hf_hub"),
        _make_item("g3-hub", "GammaLabs/Orion-3.0", "hf_hub"),
        _make_item("g4-hub", "DeltaAI/Pulse-4.2", "hf_hub"),
        _make_item("g5-hub", "EpsilonOrg/Vega-5.0", "hf_hub"),
    ]

    out = prioritize(items, set())
    indexed = _by_id(out)

    assert len(out) == len(items)
    assert set(indexed) == {item["id"] for item in items}

    prioritized = [item for item in out if item.get("priority") is not None]
    unprioritized = [item for item in out if item.get("priority") is None]

    assert all(_is_valid_priority(item["priority"]) for item in prioritized)
    assert {item["priority"] for item in prioritized} == {1, 2, 3}
    assert _is_valid_priority(indexed["g1-web"].get("priority"))
    assert indexed["g1-web"]["priority"] == indexed["g1-hub"].get("priority")
    assert len(prioritized) == 4
    assert len(unprioritized) == 2


def test_priority_order_monotonic_and_prioritized_before_unprioritized():
    items = [
        _make_item("unp-ex", "Zeta/Excluded-1.0", "hf_hub"),
        _make_item("g5-hub", "EpsilonOrg/Vega-5.0", "hf_hub"),
        _make_item("g4-hub", "DeltaAI/Pulse-4.2", "hf_hub"),
        _make_item("g3-hub", "GammaLabs/Orion-3.0", "hf_hub"),
        _make_item("g2-hub", "BetaCorp/Nova-1.0", "hf_hub"),
        _make_item("g1-hub", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("g1-web", "Acme launches Alpha-2.1", "web_search"),
        _make_item("unp-ver", "Eta/Verified-1.0", "hf_hub", verified=True),
        _make_item("unp-nonrev", "Theta/NonRev-1.0", "hf_hub", reviewable=False),
    ]

    out = prioritize(items, {"unp-ex"})
    assert len(out) == len(items)

    seen_unprioritized = False
    last_priority = 0
    for item in out:
        prio = item.get("priority")
        if prio is None:
            seen_unprioritized = True
        else:
            assert not seen_unprioritized
            assert _is_valid_priority(prio)
            assert prio >= last_priority
            last_priority = prio


def test_deterministic_ordering_across_input_permutations():
    items = [
        _make_item("c-1", "GammaLabs/Orion-3.0", "hf_hub"),
        _make_item("a-web", "Acme launches Alpha-2.1", "web_search"),
        _make_item("d-1", "DeltaAI/Pulse-4.2", "hf_hub"),
        _make_item("b-1", "BetaCorp/Nova-1.0", "hf_hub"),
        _make_item("a-hub", "Acme/Alpha-2.1", "hf_hub"),
        _make_item("e-1", "EpsilonOrg/Vega-5.0", "hf_hub"),
        _make_item("x-1", "Omega/Excluded-1.0", "hf_hub"),
    ]
    excluded = {"x-1"}

    def signature(result):
        return [(item["id"], item["priority"]) for item in result if "priority" in item]

    baseline = signature(prioritize(items, excluded))
    assert signature(prioritize(items, excluded)) == baseline
    assert signature(prioritize(list(reversed(items)), excluded)) == baseline
    assert signature(prioritize(items[3:] + items[:3], excluded)) == baseline


def test_ignores_unrelated_input_and_handles_empty(monkeypatch):
    def forbid_network(*args, **kwargs):
        raise AssertionError("network access is forbidden")

    monkeypatch.setattr(socket, "create_connection", forbid_network)
    monkeypatch.setattr(urllib.request, "urlopen", forbid_network)

    assert prioritize([], set()) == []
    assert prioritize([], {"unknown-id"}) == []

    items = [
        _make_item(
            "web-1",
            "Acme launches Alpha-2.1",
            "web_search",
            unrelated_field={"nested": [1, 2, 3]},
            extra_note="ignore me",
        ),
        _make_item(
            "hub-1",
            "Acme/Alpha-2.1",
            "hf_hub",
            unrelated_flag=True,
        ),
        _make_item(
            "hub-2",
            "BetaCorp/Nova-1.0",
            "hf_hub",
            score_hint="unused",
        ),
    ]

    out = prioritize(items, {"not-present-id"})
    indexed = _by_id(out)

    assert len(out) == 3
    assert set(indexed) == {"web-1", "hub-1", "hub-2"}
    assert _is_valid_priority(indexed["web-1"].get("priority"))
    assert indexed["web-1"]["priority"] == indexed["hub-1"].get("priority")
    assert _is_valid_priority(indexed["hub-2"].get("priority"))
    assert indexed["hub-2"]["priority"] != indexed["web-1"]["priority"]


def test_prioritizes_cited_web_announcements_above_solo_hub_without_vendor_list():
    items = [
        _make_item("hub-solo", "northstar/Pulse-7.1", "hf_hub"),
        _make_item(
            "third",
            "Introducing Pulse-2 | Acme",
            "web_search",
            "https://wire.example/news/pulse-2",
            cited=True,
        ),
        _make_item(
            "funding",
            "Acme announces funding",
            "web_search",
            "https://acme.example/news/round",
            cited=True,
        ),
        _make_item(
            "web-community",
            "Introducing Beryl-2 | Example Community",
            "web_search",
            "https://community.beryllium.example/posts/introducing-beryl-2",
            cited=True,
        ),
        _make_item(
            "web-list",
            "Introducing Cedar-4 | CedarLabs",
            "web_search",
            "https://cedarlabs.example/blog/",
            cited=True,
        ),
        _make_item(
            "web-podcast",
            "Introducing Drift-6 | DriftLabs Podcast",
            "web_search",
            "https://driftlabs.example/podcast/introducing-drift-6",
            cited=True,
        ),
        _make_item(
            "web-uncited",
            "Introducing Ember-5 | EmberWorks",
            "web_search",
            "https://emberworks.example/blog/introducing-ember-5",
            cited=False,
        ),
        _make_item(
            "web-announce-1",
            "Introducing Fable | FableCore",
            "web_search",
            "https://fablecore.example/blog/introducing-fable",
            cited=True,
        ),
        _make_item(
            "web-announce-2",
            "Introducing Glimmer-3 | GlimmerAI",
            "web_search",
            "https://glimmerai.example/news/introducing-glimmer-3",
            cited=True,
        ),
    ]
    ordered = prioritize(items, set())
    assert {i["id"] for i in ordered[:2]} == {"web-announce-1", "web-announce-2"}
    assert ordered[2]["id"] == "hub-solo"
    assert not any("priority" in i for i in ordered[3:])


def test_aliases_do_not_fill_the_queue_or_hide_other_uploaders():
    items = [
        _make_item("a", "alphaorg/Lumen-1.5", "hf_hub"),
        _make_item("b", "betaorg/lumen-1.5", "hf_hub"),
        _make_item("c", "gammaorg/LUMEN-1.5", "hf_hub"),
        _make_item("d", "alphaorg/Lumen-1.50", "hf_hub"),
        _make_item("e", "betaorg/Lumen-1.5-Chat", "hf_hub"),
    ]
    for rows in (items, items[::-1]):
        ordered = prioritize(rows, set())
        assert [i["id"] for i in ordered[:3]] == ["a", "d", "e"]
        assert [i for i in ordered if "priority" not in i] == [
            i for i in rows if i["id"] in {"b", "c"}
        ]
    items.append(_make_item("web", "Betaorg launches Lumen 1.5", "web_search"))
    selected = _by_id(prioritize(items, set()))
    assert selected["b"]["priority"] == selected["web"]["priority"] == 1
    assert "priority" not in selected["a"] and "priority" not in selected["c"]


def test_distinct_cross_source_pairs_survive_a_shared_model_name():
    items = [
        _make_item("hub-a", "Spring/Rain-1", "hf_hub"),
        _make_item("hub-b", "Falls/Rain-1", "hf_hub"),
        _make_item("web-a", "Spring announces Rain-1", "web_search"),
        _make_item("web-b", "Falls launches Rain-1", "web_search"),
    ]
    out = _by_id(prioritize(items, set()))
    assert out["hub-a"]["priority"] == out["web-a"]["priority"]
    assert out["hub-b"]["priority"] == out["web-b"]["priority"]
    assert out["hub-a"]["priority"] != out["hub-b"]["priority"]
