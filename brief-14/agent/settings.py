"""agent/model.yaml, checked: a misspelt key fails here and not as a silent default."""

from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("model.yaml")


@dataclass(frozen=True)
class Settings:
    model_id: str
    region: str
    inference: dict
    additional_fields: dict
    max_model_calls: int
    max_tokens_per_run: int


def load(path: Path = PATH) -> Settings:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    names = {field.name for field in fields(Settings)}
    if not isinstance(document, dict) or set(document) != names:
        raise ValueError(f"{path.name}: the keys must be exactly {sorted(names)}")
    return Settings(**document)
