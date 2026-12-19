"""Offline sampling and measurement. Private inputs are never passed to a model."""

from datetime import date, timedelta

from pjt03.common.config import digest, encoded

OBSERVATION = tuple((date(2026, 12, 14) + timedelta(days=n)).isoformat() for n in range(14))
OPERATION = tuple((date(2027, 2, 8) + timedelta(days=n)).isoformat() for n in range(14))
WEB_DAYS = (*OPERATION[8:], "2027-02-22")


def require(ok):
    if not ok:
        raise ValueError("invalid evaluation record")


def integer(v, minimum=0):
    require(type(v) is int and v >= minimum)
    return v


def text(v):
    require(type(v) is str and v.strip() == v and 0 < len(v) <= 4096)
    return v


def flag(v):
    require(type(v) is bool)
    return v


def seal(data):
    return {**data, "sha256": digest(encoded(data))}


def unseal(data, kind):
    payload = {k: v for k, v in data.items() if k != "sha256"}
    require(data["kind"] == kind and seal(payload) == data)
    return payload


def ratio(n, d):
    return {"n": n, "d": d, "rate": n / d if d else None}
