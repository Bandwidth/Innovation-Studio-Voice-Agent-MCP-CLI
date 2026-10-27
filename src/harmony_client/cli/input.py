"""JSON argument documents for terminal commands."""

import json
import math
import sys
from pathlib import Path
from typing import cast

from harmony_client.results import ClientError, ErrorCode, JsonValue, ValidationIssue


def _reject_constant(value: str) -> None:
    raise ValueError("Nonfinite JSON number")


def _finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite JSON number")
    return number


def _unique_object(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def load_arguments(file: str | None) -> dict[str, JsonValue]:
    if file is None:
        return {}
    try:
        if file == "-":
            document = sys.stdin.read()
        else:
            document = Path(file).read_text(encoding="utf-8")
        value = parse_json(document)
        if not isinstance(value, dict):
            raise ValueError("JSON object required")
        return cast(dict[str, JsonValue], value)
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise ClientError(
            ErrorCode.INVALID_ARGUMENTS,
            "Could not read input. Use a UTF-8 JSON object with unique keys and finite numbers; '--file -' reads stdin.",
        ) from None


def parse_json(document: str) -> JsonValue:
    try:
        return cast(
            JsonValue,
            json.loads(
                document, parse_constant=_reject_constant, parse_float=_finite_number, object_pairs_hook=_unique_object
            ),
        )
    except (ValueError, RecursionError):
        raise ClientError(ErrorCode.INVALID_ARGUMENTS, "Use valid JSON with unique keys and finite numbers.") from None


def merge_arguments(arguments: dict[str, JsonValue], supplied: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    result = dict(arguments)
    for name, value in supplied:
        if name in result:
            raise ClientError(
                ErrorCode.INVALID_ARGUMENTS,
                "Supply each argument only once across JSON, flags, and positional arguments.",
                issues=(ValidationIssue((name,), "duplicate_input"),),
            )
        result[name] = value
    return result
