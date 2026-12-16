"""Tests for discovery types and input parsers."""

import dataclasses

import pytest

from pjt03.discovery.parsers import citations, durability, hub
from pjt03.discovery.types import Hit, Invalid, clean_url


def _release(**overrides: object) -> dict[str, object]:
    """Return a valid release entry."""
    item: dict[str, object] = {
        "id": "rel-01",
        "date": "2026-09",
        "day": "2026-09-14",
        "lab": "Boreal Labs",
        "model": "Aurora-1",
        "frontier": True,
        "note": "Initial release",
        "tags": ["open"],
        "source": "https://example.org/aurora-1",
        "sourcing": "primary",
    }
    item.update(overrides)
    return item


def _durability_doc(**overrides: object) -> dict[str, object]:
    """Return a valid Durability Curve payload."""
    doc: dict[str, object] = {
        "title": "Fictional Frontier Curve",
        "url": "https://example.org/releases.json",
        "license": "CC BY 4.0 International",
        "data_through": "2026-11-30",
        "cite_as": "Example Observatory (2026)",
        "releases": [_release()],
    }
    doc.update(overrides)
    return doc


def _citation_doc(annotation: dict[str, object], text: str = "Acorn AI note.") -> dict[str, object]:
    """Return a minimal Responses API payload with one citation."""
    return {
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": text, "annotations": [annotation]}],
            }
        ]
    }


def test_types_hit_and_invalid() -> None:
    """Verify Invalid inheritance, Hit defaults, and frozen immutability."""
    assert issubclass(Invalid, ValueError)
    assert isinstance(Invalid(), Invalid)
    hit = Hit(
        route="web_search",
        external_id="https://example.org/a",
        title="A",
        url="https://example.org/a",
    )
    assert (hit.kind, hit.day, hit.attribution, hit.signal, hit.position) == (
        "unknown",
        None,
        "",
        "",
        None,
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        hit.title = "Mutated"  # type: ignore[misc]


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.org/plain",
        "javascript:alert(1)",
        "file:///etc/passwd",
        "https://user:pass@example.org/x",
        "https://127.0.0.1/admin",
        "https://localhost/check",
        "",
        None,
        123,
    ],
)
def test_clean_url_validation(bad_url: object) -> None:
    """Accept safe https URLs and reject unsafe or malformed inputs."""
    assert clean_url("https://example.org/reports/q1?v=2") == "https://example.org/reports/q1?v=2"
    with pytest.raises(Invalid):
        clean_url(bad_url)  # type: ignore[arg-type]


def test_durability_valid_and_source_hold() -> None:
    """Parse valid releases, keep frontier=False, and hold bad or absent sources."""
    rel2 = _release(
        id="rel-02",
        date="2026-10",
        lab="Acorn AI",
        model="Cedar-Mini",
        frontier=False,
        source="http://insecure.example.net/cedar",
        sourcing="secondary",
    )
    rel2.pop("day")
    rel3 = _release(id="rel-03", date="2026-11", lab="Northstar", model="Vega-2")
    rel3.pop("day")
    rel3.pop("source")
    through, hits = durability(_durability_doc(releases=[_release(), rel2, rel3]))
    assert through == "2026-11-30"
    assert hits == [
        Hit(
            "durability",
            "rel-01",
            "Aurora-1",
            "https://example.org/aurora-1",
            "primary",
            "2026-09-14",
            "Example Observatory (2026)",
            "Boreal Labs",
        ),
        Hit(
            "durability",
            "rel-02",
            "Cedar-Mini",
            None,
            "secondary",
            None,
            "Example Observatory (2026)",
            "Acorn AI",
        ),
        Hit(
            "durability",
            "rel-03",
            "Vega-2",
            None,
            "primary",
            None,
            "Example Observatory (2026)",
            "Northstar",
        ),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        [],
        _durability_doc(license="MIT"),
        _durability_doc(data_through="2026-99-01"),
        _durability_doc(releases=[]),
        {k: v for k, v in _durability_doc().items() if k != "cite_as"},
        _durability_doc(releases=[_release(frontier="yes")]),
        _durability_doc(releases=[_release(day="2026-02-30")]),
        _durability_doc(releases=[{k: v for k, v in _release().items() if k != "id"}]),
        _durability_doc(releases=[_release(sourcing="tertiary")]),
        _durability_doc(releases=[_release(tags="bad")]),
    ],
)
def test_durability_invalid(bad: object) -> None:
    """Reject malformed Durability Curve payloads with Invalid."""
    with pytest.raises(Invalid):
        durability(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("sort", ["createdAt", "trendingScore"])
def test_hub_valid_and_top20(sort: str) -> None:
    """Parse HF models up to top 20 without date assumptions."""
    items = [{"id": "boreal-labs/aurora-1"}, {"id": "solo-model"}] + [
        {"id": f"org-0/m-{i}"} for i in range(23)
    ]
    hits = hub(items, sort)
    assert len(hits) == 20
    assert (hits[0].route, hits[0].external_id, hits[0].url, hits[0].signal, hits[0].day) == (
        "hf_hub",
        "boreal-labs/aurora-1",
        "https://huggingface.co/boreal-labs/aurora-1",
        sort,
        None,
    )
    assert hits[0].title in {"boreal-labs/aurora-1", "aurora-1"}
    assert (hits[1].external_id, hits[1].title, hits[1].url) == (
        "solo-model",
        "solo-model",
        "https://huggingface.co/solo-model",
    )


@pytest.mark.parametrize(
    "data,sort",
    [
        ({}, "createdAt"),
        ([], "downloads"),
        ([{}], "trendingScore"),
        ([{"id": "a/b/c"}], "createdAt"),
        ([{"id": "/bad"}], "createdAt"),
    ],
)
def test_hub_invalid(data: object, sort: str) -> None:
    """Reject invalid HF Hub inputs or sort keys with Invalid."""
    with pytest.raises(Invalid):
        hub(data, sort)  # type: ignore[arg-type]


def test_citations_valid() -> None:
    """Parse actual url_citation ranges and omit body text."""
    text = "Acorn AI released Cedar-2 in autumn."
    doc = {
        "output": [
            {"type": "web_search_call"},
            {
                "type": "message",
                "content": [
                    {"type": "reasoning"},
                    {
                        "type": "output_text",
                        "text": text,
                        "annotations": [
                            {"type": "file_citation"},
                            {
                                "type": "url_citation",
                                "title": "Acorn",
                                "url": "https://example.org/acorn",
                                "start_index": 0,
                                "end_index": 8,
                            },
                            {
                                "type": "url_citation",
                                "title": "Cedar",
                                "url": "https://example.net/cedar",
                                "start_index": 18,
                                "end_index": 25,
                            },
                        ],
                    },
                ],
            },
        ]
    }
    hits = citations(doc)
    assert len(hits) == 2
    assert (
        hits[0].route,
        hits[0].external_id,
        hits[0].url,
        hits[0].title,
        hits[0].position,
        hits[0].attribution,
    ) == (
        "web_search",
        "https://example.org/acorn",
        "https://example.org/acorn",
        "Acorn",
        (0, 8),
        "",
    )
    assert hits[1].position == (18, 25) and hits[1].external_id == "https://example.net/cedar"


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"output": "bad"},
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "https://example.org/a",
                "start_index": -1,
                "end_index": 4,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "https://example.org/a",
                "start_index": 3,
                "end_index": 3,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "https://example.org/a",
                "start_index": 6,
                "end_index": 2,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "https://example.org/a",
                "start_index": 0,
                "end_index": 99,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "https://example.org/a",
                "start_index": True,
                "end_index": 4,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "title": "A",
                "url": "http://example.org/unsafe",
                "start_index": 0,
                "end_index": 5,
            }
        ),
        _citation_doc(
            {
                "type": "url_citation",
                "url": "https://example.org/a",
                "start_index": 0,
                "end_index": 5,
            }
        ),
    ],
)
def test_citations_invalid(bad: object) -> None:
    """Reject malformed citation payloads and invalid ranges with Invalid."""
    with pytest.raises(Invalid):
        citations(bad)  # type: ignore[arg-type]
