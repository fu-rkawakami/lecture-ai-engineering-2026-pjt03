"""Public labels for reviewed material. Discovery routes alone never imply a kind."""

SECONDARY = {"report": "報道記事", "model_card": "モデルカード", "release_record": "公開記録"}
PRODUCT_KINDS = frozenset({"official", *SECONDARY})


def publisher_name(announcement):
    """Older announcements carry only the issuer."""
    return getattr(announcement, "publisher", None) or announcement.issuer
