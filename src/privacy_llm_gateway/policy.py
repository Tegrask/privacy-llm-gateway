"""Load and validate the privacy policy (config/policy.yaml)."""

from enum import StrEnum
from pathlib import Path

import yaml
from pydantic import BaseModel, Field


class Action(StrEnum):
    PSEUDONYMIZE = "pseudonymize"
    REDACT = "redact"
    BLOCK = "block"
    ALLOW = "allow"


class Sensitivity(StrEnum):
    PERSONAL = "personal"
    SPECIAL = "special"
    CONFIDENTIAL = "confidential"
    SECRET = "secret"


class Classification(StrEnum):
    """Document classification, ordered from least to most sensitive."""

    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"

    @property
    def level(self) -> int:
        return list(Classification).index(self)


class DocumentRules(BaseModel):
    external_llm_max_classification: Classification = Classification.CONFIDENTIAL


class EntityRule(BaseModel):
    action: Action
    sensitivity: Sensitivity
    min_score: float | None = Field(default=None, ge=0, le=1)


class Policy(BaseModel):
    languages: list[str]
    default_min_score: float = Field(default=0.5, ge=0, le=1)
    entities: dict[str, EntityRule]
    # Single words that NER models wrongly tag as PERSON (greetings, sign-offs).
    not_a_person: list[str] = Field(default_factory=list)
    # Exact terms that are never masked (own company and product names).
    allow_list: list[str] = Field(default_factory=list)
    documents: DocumentRules = Field(default_factory=DocumentRules)

    def rule(self, entity_type: str) -> EntityRule | None:
        return self.entities.get(entity_type)

    def min_score(self, entity_type: str) -> float:
        rule = self.rule(entity_type)
        if rule and rule.min_score is not None:
            return rule.min_score
        return self.default_min_score

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        return cls.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")))


def load_company_terms(path: str | Path) -> dict[str, list[str]]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return {entity: [str(t) for t in terms] for entity, terms in data.items()}
