from datetime import date, datetime

import pytest

from pjt03.discovery import press
from pjt03.discovery.types import Invalid


def rss(*urls):
    items = "".join(
        f"<item><link>{url}</link><pubDate>Wed, 23 Dec 2026 09:03:00 GMT</pubDate></item>"
        for url in urls
    )
    return f"<rss><channel>{items}</channel></rss>".encode()


def test_openai_restrict_and_count(monkeypatch):
    calls = []
    url = "https://openai.com/index/fiction"

    def read(endpoint, allowed, *, kind):
        calls.append((endpoint, allowed, kind))
        return rss(url, url + "/", url + "?query=1", url + "/other", "https://example.invalid/a")

    monkeypatch.setattr(press, "safe_get", read)
    links, n = press.read("openai")
    assert n == 5 and list(links) == [url]
    assert calls == [(press.SOURCES["openai"], (press.SOURCES["openai"],), "rss")]
    assert press.counts(links, date(2026, 12, 22), date(2026, 12, 23)) == dict(
        published={"2026-12-23": 1}, issues={"2026-12-24": 1}
    )


def test_anthropic_keep_only_heading_and_same_container_date():
    body = b"""<article><header><time>Dec 21, 2026</time></header>
    <a href="/news/fiction"><h2>test</h2></a><a href="/news/unrelated">text</a></article>
    <div><div><time>Dec 19, 2026</time></div><div><a href="/news/older"><h3>other</h3></a></div></div>
    <div><a href="/news/unknown"><h3>no date</h3></a></div>"""
    links, total = press.inventory("anthropic", body)
    assert total == 3 and len(links) == 2
    assert links["https://www.anthropic.com/news/older"] == date(2026, 12, 19)
    assert press.counts(links, date(2026, 12, 1), date(2026, 12, 23))["issues"] == {}
    with pytest.raises(Invalid):
        press.inventory("anthropic", body + body.replace(b"Dec 19", b"Dec 20"))


@pytest.mark.parametrize(
    "key,url",
    [
        ("deepmind", "https://deepmind.google/blog/example/"),
        ("github", "https://blog.github.com/changelog/2026-12-23-example/"),
    ],
)
def test_single_host(key, url):
    links, n = press.inventory(key, rss(url))
    assert len(links) == n == 1
    with pytest.raises(Invalid):
        press.inventory(
            key,
            rss(
                url.replace(".com/", ".com.evil.invalid/").replace(
                    ".google/", ".google.evil.invalid/"
                )
            ),
        )


def test_cutoff_and_end_of_window():
    links = {str(i): datetime.fromisoformat(f"2026-12-{i}T18:03:01+09:00") for i in (20, 22, 23)}
    assert press.counts(links, date(2026, 12, 21), date(2026, 12, 23)) == dict(
        published={"2026-12-22": 1, "2026-12-23": 1}, issues={"2026-12-24": 1}
    )


def test_openai_quarantines_conflicting_dates_even_if_last_matches():
    base = "https://openai.com/index/"
    bad = base + "bad"
    other = base + "other"
    data = rss(bad, bad + "/", bad, other).replace(b"23 Dec", b"22 Dec", 1)
    links, total = press.inventory("openai", data)
    assert total == 4 and list(links) == [other]
    with pytest.raises(Invalid):
        press.inventory("deepmind", data.replace(base.encode(), b"https://deepmind.google/blog/"))


def test_product_filter_requires_unambiguous_publisher_category():
    base = "https://openai.com/index/"
    data = rss(*(base + slug for slug in ("a", "b", "c", "c", "d")))
    for slug, cat in (("a", "Product"), ("b", "Release"), ("c", "Product")):
        tag = (slug + "</link>").encode()
        data = data.replace(tag, tag + f"<category>{cat}</category>".encode(), 1)
    links, total = press.inventory("openai", data, product_only=True)
    assert total == 5 and list(links) == [base + "a", base + "b"]
    with pytest.raises(Invalid):
        press.inventory("github", data, product_only=True)
