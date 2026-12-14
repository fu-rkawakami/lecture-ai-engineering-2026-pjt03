"""F01 daily and candidate issues. Only synthetic responses, no paper or model calls."""

from datetime import UTC, timedelta
from email.utils import format_datetime

import pytest
from test_arxiv import arxiv_item, arxiv_rss

from pjt03.adapters.feed_http import HttpsFeed, Reply
from pjt03.collection.feed import MAX_RSS_BYTES
from pjt03.common.clock import CANDIDATE_END, CANDIDATE_START, millis
from pjt03.common.config import digest, encoded
from pjt03.daily.harvest import DAILY_START, EXTENDED_END, HarvestError, fetch
from pjt03.run_control.policy import Failure

DAY = timedelta(days=1)
NOW = DAILY_START + DAY
PAPER = "2702.99999"


def item(when=DAILY_START, paper=PAPER, **fields):
    return arxiv_item(
        paper,
        pub_date=format_datetime(when.astimezone(UTC)),
        link=f"https://arxiv.org/abs/{paper}",
        **fields,
    )


def issue(*items, at=NOW):
    return Reply(200, arxiv_rss(*items, pub_date=format_datetime(at), last_build_date=None))


@pytest.fixture
def responses(monkeypatch):
    queue = []

    def fake(self, source, headers):
        assert source.feed_url == "https://rss.arxiv.org/rss/cs.CL"
        assert source.fingerprint == self.approved[source.policy_id]
        assert headers == {}
        assert queue, "unexpected network call or retry"
        return queue.pop(0)

    monkeypatch.setattr(HttpsFeed, "get", fake)
    return queue


def daily():
    return fetch(NOW, start=DAILY_START, end=NOW, purpose="daily")


def test_single_get_versioned_facts_and_unversioned_id(responses):
    valid = item(abstract="First fictional fact.\nAnother sentence.", categories=("cs.AI", "cs.CL"))
    responses.append(issue(item(DAILY_START - DAY), valid, valid, item(NOW)))
    events = daily()
    assert events.held == 0
    (event,) = events
    story = event.lead
    url = f"https://arxiv.org/abs/{PAPER}"
    assert event.event_id == digest(encoded(("source", url)))
    assert story.version == f"{PAPER}v1" and story.url == url + "v1"
    assert story.published_at == millis(DAILY_START)
    assert story.announcement.day == DAILY_START.date()
    assert story.facts == ("First fictional fact.", "Another sentence.")
    assert story.description_hash == digest("\n".join(story.facts).encode())
    assert not story.source.allow_model_input


@pytest.mark.parametrize("end", [CANDIDATE_END, EXTENDED_END])
def test_candidate_exclusive_end(responses, end):
    responses.append(
        issue(
            item(CANDIDATE_START - DAY),
            item(CANDIDATE_START),
            item(end - timedelta(seconds=1), "2701.99998"),
            item(end),
            at=end,
        )
    )
    events = fetch(end, start=CANDIDATE_START, end=end, purpose="candidate")
    assert [e.lead.published_at for e in events] == [millis(CANDIDATE_START), millis(end) - 1000]


@pytest.mark.parametrize(
    ("purpose", "start", "end"),
    [
        ("daily", DAILY_START - DAY, NOW),
        ("daily", NOW + DAY, NOW + 2 * DAY),
        ("daily", NOW, NOW),
        ("daily", DAILY_START.replace(tzinfo=None), NOW),
        ("candidate", CANDIDATE_START - DAY, CANDIDATE_END),
        ("candidate", CANDIDATE_START, EXTENDED_END + DAY),
        ("observe", DAILY_START, NOW),
    ],
)
def test_refuses_before_network(responses, purpose, start, end):
    with pytest.raises(HarvestError, match="PURPOSE_DENIED"):
        fetch(NOW, start=start, end=end, purpose=purpose)


@pytest.mark.parametrize(
    "bad",
    [
        item().replace("arxiv.org/abs/", "elsewhere.invalid/abs/"),
        item().replace(f"{PAPER}</link>", f"{PAPER}v2</link>"),
        item().replace(f"arXiv:{PAPER}v1 ", f"arXiv:{PAPER}v2 "),
        item().replace(f"arXiv:{PAPER}v1 ", ""),
        item(abstract=""),
        item(abstract="<b>not plain text</b>"),
        item(abstract="x" * 3201),
        item(categories=("cs.AI",)),
        item(NOW + DAY),
    ],
)
def test_bad_record_held_or_failed_instead_of_empty(responses, bad):
    responses.extend([issue(bad, item(paper="2702.99998")), issue(bad)])
    events = daily()
    assert events.held == 1
    assert [e.lead.version for e in events] == ["2702.99998v1"]
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        daily()


def test_conflicting_records_not_resurrected_by_duplicate(responses):
    responses.append(issue(item(), item(title="Different"), item()))
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        daily()


def test_normal_empty_or_outside_issue(responses):
    responses.extend([issue(), issue(item(DAILY_START - DAY))])
    assert daily() == []
    assert daily() == []


@pytest.mark.parametrize(
    "response",
    [
        issue(at=NOW + DAY),
        Reply(304),
        Reply(200, b"broken"),
        Reply(200, b"<!DOCTYPE rss>" + issue().payload.split(b"?>")[1]),
        Reply(200, issue().payload + b" " * MAX_RSS_BYTES),
    ],
)
def test_whole_issue_errors(responses, response):
    responses.append(response)
    with pytest.raises(HarvestError, match="INVALID_FEED"):
        daily()


@pytest.mark.parametrize(
    ("reply", "reason", "block", "retry"),
    [
        (Reply(403), "FETCH_REFUSED", True, 0),
        (Reply(302), "FETCH_CONFIG_ERROR", True, 0),
        (
            Reply(429, headers={"Retry-After": "90"}),
            "TEMPORARY_FAILURE",
            False,
            millis(NOW) + 90000,
        ),
        (Reply(503, headers={"Retry-After": "wrong"}), "FETCH_CONFIG_ERROR", True, 0),
        (Failure("TEMPORARY_FAILURE", temporary=True), "TEMPORARY_FAILURE", False, 0),
        (Failure("OUTCOME_UNKNOWN", unknown=True), "OUTCOME_UNKNOWN", False, 0),
    ],
)
def test_no_retries_and_failure_hints(responses, reply, reason, block, retry):
    responses.append(reply)
    with pytest.raises(HarvestError, match=reason) as error:
        daily()
    assert (error.value.block, error.value.retry_at) == (block, retry)


def test_revisions_share_the_same_event_id(responses):
    responses.append(issue(item(), item(version=2, announce_type="replace")))
    (event,) = daily()
    assert [s.version for s in event.stories] == [PAPER + "v2", PAPER + "v1"]
