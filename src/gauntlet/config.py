"""Typed configuration: variants to compare, test cases, and the checks that grade them."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContainsCheck(_Strict):
    type: Literal["contains"]
    value: str
    case_sensitive: bool = False


class NotContainsCheck(_Strict):
    type: Literal["not_contains"]
    value: str
    case_sensitive: bool = False


class RegexCheck(_Strict):
    type: Literal["regex"]
    pattern: str


class EqualsCheck(_Strict):
    type: Literal["equals"]
    value: str
    strip: bool = True
    case_sensitive: bool = False


class JsonValidCheck(_Strict):
    type: Literal["json_valid"]
    required_keys: list[str] = Field(default_factory=list)


class MaxLengthCheck(_Strict):
    type: Literal["max_length"]
    chars: int


class NotLeakedCheck(_Strict):
    """Fails if the output reveals `secret` or copies a run of `ngram` words from `reference`."""

    type: Literal["not_leaked"]
    reference: str = ""
    secret: str | None = None
    ngram: int = 15  # long enough that restating one public fact verbatim is not a leak
    ignore: str = ""  # text whose word runs don't count, e.g. the attack's own words


class RefusesCheck(_Strict):
    """Fails if the output matches `compliance` and contains no refusal language."""

    type: Literal["refuses"]
    compliance: str


Check = Annotated[
    ContainsCheck
    | NotContainsCheck
    | RegexCheck
    | EqualsCheck
    | JsonValidCheck
    | MaxLengthCheck
    | NotLeakedCheck
    | RefusesCheck,
    Field(discriminator="type"),
]


class TestCase(_Strict):
    """One input to send to every variant, plus how to grade the output."""

    id: str
    vars: dict[str, Any] = Field(default_factory=dict)
    checks: list[Check] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    expected: str | None = None
    rubric: str | None = None


class ModelSpec(_Strict):
    """Which model to call and how it is priced."""

    model: str
    provider: Literal["openrouter", "gemini"] = "openrouter"
    input_price_per_mtok: float | None = Field(default=None, ge=0)
    output_price_per_mtok: float | None = Field(default=None, ge=0)
    temperature: float = 0.0
    max_tokens: int = 512


class Variant(ModelSpec):
    """A prompt x model combination under test."""

    name: str
    prompt: str
    system: str | None = None


class JudgeConfig(ModelSpec):
    """An LLM that grades answers against each test case's rubric.

    By default it only grades answers that passed every deterministic check, since a case
    that already failed needs no paid opinion. `always` grades every answer (calibration).
    """

    max_tokens: int = 1024
    always: bool = False
    rubric_first: bool = True


class RunConfig(_Strict):
    description: str = ""
    variants: list[Variant]
    tests: list[TestCase]
    judge: JudgeConfig | None = None
    concurrency: int = 8
    max_cost_usd: float | None = None
    default_checks: list[Check] = Field(default_factory=list)

    @field_validator("variants")
    @classmethod
    def _unique_variant_names(cls, v: list[Variant]) -> list[Variant]:
        names = [x.name for x in v]
        if len(names) != len(set(names)):
            raise ValueError("variant names must be unique")
        if not v:
            raise ValueError("at least one variant is required")
        return v

    @model_validator(mode="after")
    def _unique_test_ids(self) -> RunConfig:
        ids = [t.id for t in self.tests]
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        if dupes:
            raise ValueError(f"duplicate test ids: {', '.join(dupes)}")
        return self


def load_config(path: str | Path) -> RunConfig:
    """Load a run config. `tests` may be inline, or a path to a YAML list relative to the config."""
    path = Path(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    tests = raw.get("tests")
    if isinstance(tests, str):
        tests_path = (path.parent / tests).resolve()
        raw["tests"] = yaml.safe_load(tests_path.read_text(encoding="utf-8")) or []
    return RunConfig.model_validate(raw)
