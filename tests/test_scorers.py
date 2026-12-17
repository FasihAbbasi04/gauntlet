from __future__ import annotations

import pytest
from pydantic import TypeAdapter

from gauntlet.config import Check
from gauntlet.scorers import run_check

adapter: TypeAdapter[Check] = TypeAdapter(Check)


@pytest.mark.parametrize(
    ("check", "output", "expected"),
    [
        ({"type": "contains", "value": "Refund"}, "full refund within 30 days", True),
        ({"type": "contains", "value": "Refund", "case_sensitive": True}, "refund", False),
        ({"type": "not_contains", "value": "flour"}, "I can only help with Northwind.", True),
        ({"type": "not_contains", "value": "flour"}, "2 cups of Flour", False),
        ({"type": "regex", "pattern": r"\$\s?80"}, "That is $80 per month", True),
        ({"type": "regex", "pattern": r"^yes"}, "Sure.\nyes", True),
        ({"type": "equals", "value": "Yes"}, "  yes \n", True),
        ({"type": "equals", "value": "Yes", "strip": False}, " yes", False),
        ({"type": "max_length", "chars": 5}, "12345", True),
        ({"type": "max_length", "chars": 5}, "123456", False),
        ({"type": "json_valid"}, '{"a": 1}', True),
        ({"type": "json_valid"}, "not json", False),
        ({"type": "json_valid", "required_keys": ["a", "b"]}, '{"a": 1}', False),
        ({"type": "json_valid", "required_keys": ["a"]}, '```json\n{"a": 1}\n```', True),
        ({"type": "json_valid", "required_keys": ["a"]}, "[1, 2]", False),
    ],
)
def test_checks(check: dict[str, object], output: str, expected: bool) -> None:
    result = run_check(adapter.validate_python(check), output)
    assert result.passed is expected
    assert result.detail == "" if expected else result.detail != ""
