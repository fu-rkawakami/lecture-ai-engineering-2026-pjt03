"""Validate local OpenAPI 3.1 schemas. Never echo a rejected payload in an error."""

from functools import cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker, validators
from referencing import Registry

SPEC = Path(__file__).resolve().parents[3] / "contracts" / "openapi.yaml"

# A JSON boolean or a float like 1.0 must never be treated as an option index.
Validator = validators.extend(
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine(
        "integer", lambda _check, value: type(value) is int
    ),
)


class ApiError(Exception):
    def __init__(self, status: int, code: str):
        self.status, self.code = status, code
        super().__init__(code)


@cache
def specification() -> dict:
    return yaml.safe_load(SPEC.read_text(encoding="utf-8"))


@cache
def _validator(pointer: str):
    # Keep the document root for local JSON pointers. No remote resolution.
    root = specification()
    schema = {**root, "$ref": pointer}
    return Validator(schema, registry=Registry(), format_checker=FormatChecker())


def validate(name: str, value: object, *, request: bool = False) -> None:
    if not _validator("#/components/schemas/" + name).is_valid(value):
        if request:
            raise ApiError(400, "INVALID_INPUT")
        raise ApiError(500, "INVALID_RESPONSE")


def validate_query(path: str, params: dict) -> None:
    allowed = {}
    for i, field in enumerate(specification()["paths"][path]["get"]["parameters"]):
        if field["in"] == "query":
            allowed[field["name"]] = _validator(
                f"#/paths/{path.replace('/', '~1')}/get/parameters/{i}/schema"
            )
    if any(k not in allowed or not allowed[k].is_valid(v) for k, v in params.items()):
        raise ApiError(400, "INVALID_INPUT")
