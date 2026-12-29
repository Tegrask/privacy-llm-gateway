"""Apply the privacy policy to text: detect, resolve overlaps, pseudonymize / redact / block."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from presidio_analyzer import AnalyzerEngine, RecognizerResult

from .detection import cached_analyzer
from .language import detect_language
from .policy import Action, Policy
from .vault import Vault

# When overlapping detections disagree, the strictest action wins (privacy first).
_STRICTNESS = {Action.BLOCK: 3, Action.REDACT: 2, Action.PSEUDONYMIZE: 1, Action.ALLOW: 0}

# libphonenumber accepts "03.04.2026" as a valid number (score 0.4); dates are not phones.
_DATE_LIKE = re.compile(r"\d{1,4}[./-]\d{1,2}[./-]\d{1,4}")


@dataclass(frozen=True)
class Finding:
    """One masked span. Holds NO original text, so it is safe to log and trace."""

    entity_type: str
    action: Action
    sensitivity: str
    score: float
    start: int
    end: int
    replacement: str | None  # placeholder or redaction marker, None for block


@dataclass
class MaskResult:
    text: str
    language: str
    findings: list[Finding] = field(default_factory=list)

    @property
    def blocked(self) -> list[Finding]:
        return [f for f in self.findings if f.action is Action.BLOCK]


class RequestBlocked(Exception):
    def __init__(self, entity_types: list[str]):
        self.entity_types = sorted(set(entity_types))
        super().__init__(f"request contains blocked data: {', '.join(self.entity_types)}")


class PrivacyFilter:
    def __init__(self, policy: Policy, company_terms: dict[str, list[str]],
                 analyzer: AnalyzerEngine | None = None):
        self.policy = policy
        self.analyzer = analyzer or cached_analyzer(
            tuple(policy.languages),
            tuple((k, tuple(v)) for k, v in sorted(company_terms.items())))
        self._not_a_person = {w.casefold() for w in policy.not_a_person}
        self._allow = {w.casefold() for w in policy.allow_list}

    def _is_false_positive(self, r: RecognizerResult, text: str, lang: str) -> bool:
        value = text[r.start:r.end].strip()
        if value.casefold() in self._allow:
            return True
        if r.entity_type == "PHONE_NUMBER" and _DATE_LIKE.fullmatch(value):
            return True
        if r.entity_type == "PERSON" and len(value.split()) == 1:
            word = value.casefold()
            stop_words = self.analyzer.nlp_engine.nlp[lang].Defaults.stop_words
            # "Darf ich ..." was tagged PERSON: single tokens that are stop words are no names.
            return word in self._not_a_person or word in stop_words
        return False

    # --- detection ---------------------------------------------------------------------

    def detect(self, text: str, language: str | None = None) -> tuple[str, list[RecognizerResult]]:
        lang = language or detect_language(text, tuple(self.policy.languages))
        results = self.analyzer.analyze(text=text, language=lang)
        actionable = []
        for r in results:
            rule = self.policy.rule(r.entity_type)
            if rule is None or rule.action is Action.ALLOW:
                continue
            if r.score < self.policy.min_score(r.entity_type):
                continue
            if self._is_false_positive(r, text, lang):
                continue
            actionable.append(r)
        return lang, actionable

    def _merge_overlaps(self, results: list[RecognizerResult]) -> list[tuple[int, int, RecognizerResult]]:
        """Merge overlapping spans into one span covering all of them.

        Taking the union (instead of keeping only the "best" span) guarantees that no part
        of any detected value stays visible. The merged span gets the type of its strictest,
        then highest-scoring, then longest member.
        """
        def rank(r: RecognizerResult):
            return (_STRICTNESS[self.policy.rule(r.entity_type).action], r.score, r.end - r.start)

        merged: list[tuple[int, int, RecognizerResult]] = []
        for r in sorted(results, key=lambda r: (r.start, -r.end)):
            if merged and r.start < merged[-1][1]:
                start, end, best = merged[-1]
                merged[-1] = (start, max(end, r.end), max(best, r, key=rank))
            else:
                merged.append((r.start, r.end, r))
        return merged

    # --- masking -----------------------------------------------------------------------

    def mask(self, text: str, vault: Vault, language: str | None = None) -> MaskResult:
        lang, results = self.detect(text, language)
        spans = self._merge_overlaps(results)

        findings: list[Finding] = []
        out, cursor = [], 0
        for start, end, r in spans:
            rule = self.policy.rule(r.entity_type)
            value = text[start:end]
            if rule.action is Action.PSEUDONYMIZE:
                replacement = vault.placeholder_for(r.entity_type, value)
            elif rule.action is Action.REDACT:
                replacement = f"[REDACTED:{r.entity_type}]"
            else:  # BLOCK: nothing will be sent, but keep the text masked anyway
                replacement = f"[BLOCKED:{r.entity_type}]"
            out.append(text[cursor:start])
            out.append(replacement)
            cursor = end
            findings.append(Finding(
                entity_type=r.entity_type, action=rule.action, sensitivity=rule.sensitivity.value,
                score=round(r.score, 3), start=start, end=end,
                replacement=None if rule.action is Action.BLOCK else replacement))
        out.append(text[cursor:])
        return MaskResult(text="".join(out), language=lang, findings=findings)

    def mask_messages(self, messages: list[dict], vault: Vault) -> tuple[list[dict], list[MaskResult]]:
        """Mask every text message of an OpenAI-style chat. Raises RequestBlocked if needed."""
        masked, results = [], []
        for msg in messages:
            content = msg.get("content")
            if isinstance(content, str):
                res = self.mask(content, vault)
                results.append(res)
                masked.append({**msg, "content": res.text})
            else:
                masked.append(msg)
        blocked = [f.entity_type for r in results for f in r.blocked]
        if blocked:
            raise RequestBlocked(blocked)
        return masked, results
