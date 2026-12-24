from datetime import UTC, datetime

import pytest
from defusedxml.common import DTDForbidden

from scripts.probe_media_links import parse

RSS = "https://codezine.jp/article/detail/123456789"
ATOM = "https://www.publickey1.jp/blog/26/fiction_example.html"
AT = datetime(2026, 12, 23, 15, tzinfo=UTC)


def rss(url=RSS):
    item = f"<item><link>{url}</link><title>fiction</title><pubDate>Thu, 24 Dec 2026 00:00:00 +0900</pubDate><description>ignore</description></item>"
    return f"<rss><channel>{item}{item}</channel></rss>".encode()


def atom(url=ATOM):
    return f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><link rel="self" href="https://example.invalid/"/><link href="{url}"/><published>2026-12-23T15:00:00Z</published><updated>2026-12-24T12:34:56Z</updated><content>ignore</content></entry></feed>""".encode()


def test_only_unique_links_and_publication_time():
    assert parse("codezine", rss()) == {RSS: AT}
    assert parse("publickey", atom()) == {ATOM: AT}


@pytest.mark.parametrize(
    "data",
    [
        rss(ATOM),
        rss(RSS + "?tracking=1"),
        rss("https://example.invalid"),
        rss().replace(b"+0900", b""),
        atom(),
        b"x" * 1048577,
    ],
)
def test_reject_invalid_feed(data):
    with pytest.raises(ValueError):
        parse("codezine", data)


def test_no_external_entities_or_duplicate_date():
    with pytest.raises(DTDForbidden):
        parse("codezine", b"<!DOCTYPE rss>" + rss())
    with pytest.raises(ValueError):
        parse(
            "publickey",
            atom().replace(
                b"</published>", b"</published><published>2026-12-23T15:00:00Z</published>"
            ),
        )
