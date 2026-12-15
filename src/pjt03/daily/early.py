"""Separate owner-only run. Dates and inputs cannot be set by a web request."""

from datetime import datetime

from pjt03.common.clock import JST

START = datetime(2026, 12, 16, tzinfo=JST)
LAST = datetime(2026, 12, 27, tzinfo=JST)
STOP = datetime(2026, 12, 28, tzinfo=JST)
URL = "https://rss.arxiv.org/rss/cs.IR"
SOURCE_ID = "arxiv_cs_ir"
POLICY_ID = "arxiv-cs-ir-early-v1"
