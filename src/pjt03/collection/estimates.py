"""Fixed title/category estimates for sampling only. No model or store access."""

import re
import unicodedata
from typing import Literal

type Estimate = Literal["relevant", "likely_out", "unknown"]

MECHANICAL_RULE_ID = "cs-cl-title-category-heuristic"
MECHANICAL_RULE_VERSION = "v1"

_RELEVANT_TITLE_RE = re.compile(
    r"\b("
    r"language models?|llms?|large language|transformers?|attention|rag|"
    r"retrieval[- ]augmented|agents?|agentic|prompt(?:ing|s)?|"
    r"fine[- ]tun(?:e|ed|ing)|alignment|rlhf|dpo|preference optimization|"
    r"benchmarks?|evaluat(?:e|ed|ing|ion)|reasoning|multimodal|"
    r"code generation|coding|tool use|function calling|instruction|"
    r"hallucinations?|safety|jailbreaks?|guardrails?|"
    r"quantiz(?:e|ed|ing|ation)|distill(?:ed|ing|ation)|inference|"
    r"tokeniz(?:e|er|ing|ation)|embeddings?|semantic search|"
    r"summariz(?:e|ing|ation)|translation|question answering|dialog(?:ue)?|"
    r"chatbots?|named entity|sentiment|natural language|nlp|"
    r"synthetic data|structured output"
    r")\b"
)
_LIKELY_OUT_TITLE_RE = re.compile(
    r"\b("
    r"erratum|corrigendum|retraction|preface|proceedings|"
    r"workshop summary|shared task overview|"
    r"phonolog(?:y|ical)|morpholog(?:y|ical)|etymolog(?:y|ical)|"
    r"historical linguistics|ancient|sanskrit|latin|cuneiform|hieroglyph|"
    r"dialects?|dialectal|prosod(?:y|ic)|acoustic model|audiometric|"
    r"eeg|fmri|clinical trial|radiology|pathology"
    r")\b"
)
_OUT_ADJACENT_CATS = frozenset(
    {"q-bio.NC", "q-bio.QM", "q-bio.BM", "physics.soc-ph", "eess.SP", "math.LO"}
)


def classify_item_mechanical(
    title: object,
    categories: object,
    announce_type: object = None,
) -> Estimate:
    """Deterministic title/category heuristic. Strictly mechanical and NOT F02."""
    if (
        not isinstance(title, str)
        or not title.strip()
        or not isinstance(categories, list)
        or not categories
    ):
        return "unknown"
    norm_title = unicodedata.normalize("NFC", title).casefold()
    cats = {unicodedata.normalize("NFC", c) for c in categories if isinstance(c, str) and c.strip()}
    if not cats:
        return "unknown"
    rel_hit = bool(_RELEVANT_TITLE_RE.search(norm_title))
    out_hit = bool(_LIKELY_OUT_TITLE_RE.search(norm_title))
    if rel_hit and not out_hit:
        return "relevant"
    if out_hit and not rel_hit:
        return "likely_out"
    if rel_hit and out_hit:
        return "unknown"
    if "cs.CL" not in cats or (announce_type == "cross" and bool(cats & _OUT_ADJACENT_CATS)):
        return "likely_out"
    return "unknown"
