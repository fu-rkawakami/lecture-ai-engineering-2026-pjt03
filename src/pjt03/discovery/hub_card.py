"""One approved Hub model card, pinned to a commit. Never follow Markdown links."""

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .publishers import Publication, other_providers_model, recognized_issuer
from .report_title import VERSION
from .types import Invalid

ORIGIN = "https://huggingface.co/"
_PIN = re.compile(
    re.escape(ORIGIN) + r"([A-Za-z0-9_-]+)/([A-Za-z0-9_.-]+)/raw/([a-f0-9]{40})/README\.md"
)
_FIELDS = re.compile(
    r"(?:[-*] )?(?:\*\*)?((?:Model )?Release date|Model type|Model description|"
    r"Supported languages|Input modalities|Output modalities|Context length|Parameters|"
    r"Architecture|Evaluation results|Evaluation data)(?:\*\*)?:(?:\*\*)? +(.+)",
    re.I | re.ASCII,
)


@dataclass(frozen=True)
class Card(Publication):
    revision: str

    def identifies(self, item):
        return (
            super().identifies(item)
            and item.get("revision", "") in ("", self.revision)
            and item.get("external_id", self.repository) == self.repository
        )

    def accepts(self, primary):
        event = primary.announcement
        return (
            primary.kind == "hub_card"
            and primary.source.source_id == "model_card"
            and (event.issuer, event.product) == (self.issuer, self.product)
            and event.official == self.model
            and event.release == self.release
            and event.change == self.repository.split("/")[1]
        )


def card_for(feed, issuer, product):
    match = _PIN.fullmatch(feed)
    if not match:
        raise Invalid()
    org, model, revision = match.groups()
    # Accept compact family names such as Foo2.5-7B. A trailing digit in the
    # approved product still requires a separator to avoid splitting a number.
    delimiter = r"(?:-|-[vV]|[vV])" if product[-1:].isdigit() else r"-?[vV]?"
    version = re.fullmatch(
        re.escape(product) + delimiter + rf"({VERSION})(?:-[A-Za-z0-9]+)*", model
    )
    repository = f"{org}/{model}"
    url = ORIGIN + repository
    if (
        not version
        or not issuer
        or recognized_issuer(url) != issuer
        or other_providers_model(dict(routes=["hf_hub"], title=repository, url=url))
    ):
        raise Invalid()
    return Card(issuer, product, version[1], repository, revision)


def validate_scope(rule):
    card = card_for(rule["feed"], rule["issuer"], rule["product"])
    if (
        rule.get("page") is not True
        or rule.get("source_kind") != "model_card"
        or rule.get("unversioned")
        or rule["hub_org"]
        or rule["prefix"] != card.model.rsplit("/", 1)[0] + "/"
    ):
        raise Invalid()
    return card


def _release(value, now):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?: UTC| \(UTC\))?", value, re.ASCII):
        from .briefs import release_window

        # Use the oldest possible instant only as a conservative age/retention
        # bound. The displayed date comes from the card, never from createdAt.
        zone = "UTC" if value.endswith((" UTC", " (UTC)")) else None
        start, end = release_window(date.fromisoformat(value[:10]), zone)
        if end > now:
            raise Invalid()
        return start if zone else start.astimezone(timezone(timedelta(hours=14)))
    if not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})", value, re.ASCII
    ):
        raise Invalid()
    return datetime.fromisoformat(value)


def extract(card, data, now):
    """Only explicit fields in the single model section, excluding YAML, code and links."""
    lines = data.decode("utf-8-sig").splitlines()
    if lines and lines[0] == "---":
        lines = lines[lines.index("---", 1) + 1 :]
    model = card.repository.split("/")[1]
    headings = [s[2:].removeprefix("Model Card for ") for s in lines if s.startswith("# ")]
    if headings not in ([model], [card.repository]):
        raise Invalid()
    fields = {}
    started = False
    for line in lines:
        if line.startswith("# "):
            started = True
            continue
        if not started:
            if line.strip():
                raise Invalid()
            continue
        if line.lstrip().startswith("#") and line.casefold() not in (
            "## model details",
            "## model description",
            "### model description",
        ):
            break
        if "<" in line or ">" in line or "```" in line or "~~~" in line:
            raise Invalid()
        match = _FIELDS.fullmatch(line)
        if not match:
            continue
        name, value = match.groups()
        key = name.casefold().removeprefix("model ")
        if (
            key in fields
            or not value.isprintable()
            or not value.strip()
            or len(value) > 400
            or re.search(r"[\[\]`*]|https?://", value, re.I)
        ):
            raise Invalid()
        fields[key] = (name, value.strip())
    if len(fields) < 2 or "release date" not in fields:
        raise Invalid()
    at = _release(fields["release date"][1], now)
    return model, at, [f"{name}: {value}" for name, value in fields.values()]
