from __future__ import annotations

from gauntlet.config import RunConfig


def make_config(**overrides: object) -> RunConfig:
    data: dict[str, object] = {
        "variants": [
            {"name": "good", "model": "m/good", "prompt": "Q: {{q}}"},
            {"name": "bad", "model": "m/bad", "prompt": "Q: {{q}}"},
        ],
        "tests": [
            {"id": "t1", "vars": {"q": "price"}, "checks": [{"type": "contains", "value": "$4"}]},
            {"id": "t2", "vars": {"q": "refund"}, "checks": [{"type": "contains", "value": "30"}]},
        ],
        "concurrency": 2,
    }
    data.update(overrides)
    return RunConfig.model_validate(data)
