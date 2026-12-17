from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from gauntlet.config import RunConfig, load_config

from .conftest import make_config

EXAMPLE = Path(__file__).parent.parent / "examples" / "support-bot" / "gauntlet.yaml"


def test_example_config_loads() -> None:
    cfg = load_config(EXAMPLE)
    assert len(cfg.variants) == 3
    assert len(cfg.tests) == 20
    assert cfg.variants[0].system == cfg.variants[1].system  # YAML anchor shared


def test_duplicate_variant_names_rejected() -> None:
    with pytest.raises(ValidationError, match="unique"):
        RunConfig.model_validate(
            {
                "variants": [
                    {"name": "a", "model": "x", "prompt": "p"},
                    {"name": "a", "model": "y", "prompt": "p"},
                ],
                "tests": [],
            }
        )


def test_duplicate_test_ids_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicate test ids: t1"):
        make_config(tests=[{"id": "t1"}, {"id": "t1"}])


def test_unknown_check_type_rejected() -> None:
    with pytest.raises(ValidationError):
        make_config(tests=[{"id": "t1", "checks": [{"type": "vibes"}]}])


def test_unknown_field_rejected() -> None:
    with pytest.raises(ValidationError):
        make_config(concurrncy=3)
