"""Custom Presidio recognizers for entities the built-in ones do not cover (well).

All recognizers here are pattern based and language independent: a French social security
number can appear in an English e-mail, so each one is registered for every language.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from presidio_analyzer import EntityRecognizer, PatternRecognizer, RecognizerResult
from presidio_analyzer.nlp_engine import NlpArtifacts


@dataclass(frozen=True)
class GroupPattern:
    """A regex whose named group ``v`` is the sensitive value (the rest is context)."""

    name: str
    regex: re.Pattern[str]
    score: float
    validator: Callable[[str], bool] | None = None


class GroupPatternRecognizer(EntityRecognizer):
    """Like PatternRecognizer, but masks only the named group ``v`` of each match.

    Needed when the trigger word must stay readable: in "Passwort: hunter2!" only
    "hunter2!" is secret, and in "geboren am 03.04.1988" only the date is.
    """

    def __init__(self, entity: str, patterns: list[GroupPattern], language: str):
        self.patterns = patterns
        super().__init__(supported_entities=[entity], supported_language=language,
                         name=f"{entity}_{language}")

    def load(self) -> None:  # nothing to load
        pass

    def analyze(self, text: str, entities: list[str],
                nlp_artifacts: NlpArtifacts | None = None) -> list[RecognizerResult]:
        results = []
        for p in self.patterns:
            for m in p.regex.finditer(text):
                value = m.group("v")
                if not value or (p.validator and not p.validator(value)):
                    continue
                results.append(RecognizerResult(
                    entity_type=self.supported_entities[0],
                    start=m.start("v"), end=m.end("v"), score=p.score,
                    analysis_explanation=None,
                    recognition_metadata={RecognizerResult.RECOGNIZER_NAME_KEY: self.name,
                                          "pattern": p.name},
                ))
        return results


# --- French social security number (NIR) ------------------------------------------------

def valid_fr_nir(value: str) -> bool:
    """13 digits + 2-digit key, key = 97 - (number mod 97). Corsica: 2A -> 19, 2B -> 18."""
    digits = re.sub(r"\s", "", value).upper()
    if len(digits) != 15:
        return False
    body, key = digits[:13], digits[13:]
    body = body.replace("2A", "19", 1) if body[5:7] == "2A" else body
    body = body.replace("2B", "18", 1) if body[5:7] == "2B" else body
    if not (body.isdigit() and key.isdigit()):
        return False
    return 97 - int(body) % 97 == int(key)


FR_NIR_PATTERN = GroupPattern(
    name="fr_nir",
    regex=re.compile(
        r"(?<![\w])(?P<v>[12]\s?\d{2}\s?(?:0[1-9]|1[0-2]|[2-9]\d)\s?(?:\d{2}|2[AB])"
        r"\s?\d{3}\s?\d{3}\s?\d{2})(?![\w])", re.IGNORECASE),
    score=0.95,
    validator=valid_fr_nir,
)


# --- Date of birth (only with a birth keyword, plain dates stay readable) ---------------

_MONTHS = (
    "januar|februar|märz|maerz|april|mai|juni|juli|august|september|oktober|november|dezember|"
    "january|february|march|may|june|july|october|december|"
    "janvier|février|fevrier|mars|avril|juin|juillet|août|aout|septembre|octobre|novembre|décembre"
)
_DATE = (
    rf"\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2,4}}|\d{{4}}-\d{{2}}-\d{{2}}"
    rf"|\d{{1,2}}\.?\s+(?:{_MONTHS})\s+\d{{4}}|(?:{_MONTHS})\s+\d{{1,2}},?\s+\d{{4}}"
)
_BIRTH_KEYWORDS = (
    r"geboren(?:\s+am)?|geb\.|geburtsdatum|geburtstag|"
    r"born(?:\s+on)?|date\s+of\s+birth|d\.?o\.?b\.?|birthday|"
    r"née?(?:\s+le)?|date\s+de\s+naissance"
)
DOB_PATTERN = GroupPattern(
    name="date_of_birth",
    regex=re.compile(rf"(?:{_BIRTH_KEYWORDS})\s*[:\-]?\s*(?P<v>{_DATE})", re.IGNORECASE),
    score=0.9,
)


# --- Postal addresses (street + number, optional postcode + city) -----------------------

_DE_STREET = r"(?:straße|strasse|str\.|weg|allee|platz|gasse|ring|damm|ufer|chaussee)"
_FR_STREET = r"(?:rue|avenue|av\.|boulevard|bd|place|impasse|chemin|allée|quai|cours)"
_UK_STREET = (r"(?:Street|St|Road|Rd|Lane|Ln|Avenue|Ave|Close|Drive|Dr|Way|Place|Square|"
              r"Terrace|Crescent|Gardens|Grove|Mews)")
_CAP = r"[A-ZÄÖÜÀ-Ý][\wäöüßà-ÿ'’-]*"

ADDRESS_PATTERNS = [
    GroupPattern(  # Hauptstraße 5 | Karl-Marx-Allee 12a, 10178 Berlin
        name="address_de",
        regex=re.compile(
            rf"(?P<v>{_CAP}(?:[ -]{_CAP})*[ -]?(?i:{_DE_STREET})\s+\d{{1,4}}\s?[a-zA-Z]?\b"
            rf"(?:\s*,\s*\d{{5}}\s+{_CAP}(?:[ -]{_CAP})*)?)"),
        score=0.85,
    ),
    GroupPattern(  # 12 rue de la Paix, 75002 Paris | 8 bis avenue Victor Hugo
        name="address_fr",
        regex=re.compile(
            rf"(?P<v>\d{{1,4}}(?:\s?(?:bis|ter))?,?\s+(?i:{_FR_STREET})\s+"
            rf"(?:(?i:de\s+la|de\s+l'|du|des|de|d')\s?)?{_CAP}(?:\s+{_CAP}){{0,3}}"
            rf"(?:\s*,\s*\d{{5}}\s+{_CAP}(?:[ -]{_CAP})*)?)"),
        score=0.85,
    ),
    GroupPattern(  # 221 Baker Street, London NW1 6XE
        name="address_uk",
        regex=re.compile(
            rf"(?P<v>\d{{1,4}}\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){{0,3}}\s+{_UK_STREET}\b"
            rf"(?:,\s*[A-Z][a-z]+(?:\s[A-Z][a-z]+)?)?"
            rf"(?:,?\s*[A-Z]{{1,2}}\d[A-Z\d]?\s*\d[A-Z]{{2}})?)"),
        score=0.85,
    ),
]


# --- E-mail fallback -----------------------------------------------------------------------
# Presidio's EmailRecognizer only accepts public top-level domains. Internal company domains
# (anna.weber@lumora.local, @corp.internal, @mail.example) were therefore NOT masked: 0/12 in
# the baseline eval. This fallback accepts any domain.

EMAIL_FALLBACK_PATTERN = GroupPattern(
    name="email_any_tld",
    regex=re.compile(r"(?<![\w.+-])(?P<v>[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)"),
    score=0.9,
)


# --- Credentials -------------------------------------------------------------------------

SECRET_PATTERNS = [
    GroupPattern("api_key_sk", re.compile(r"(?P<v>\bsk-[A-Za-z0-9_\-]{20,})"), 0.95),
    GroupPattern("aws_access_key", re.compile(r"(?P<v>\bAKIA[0-9A-Z]{16}\b)"), 0.95),
    GroupPattern("github_token", re.compile(r"(?P<v>\bgh[pousr]_[A-Za-z0-9]{30,})"), 0.95),
    GroupPattern("slack_token", re.compile(r"(?P<v>\bxox[abposr]-[A-Za-z0-9-]{10,})"), 0.95),
    GroupPattern("private_key", re.compile(
        r"(?P<v>-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----)"), 0.99),
    GroupPattern("password_value", re.compile(
        r"(?:password|passwort|kennwort|mot\s+de\s+passe|mdp|pwd)\s*(?:is|ist|est|lautet)?\s*[:=]?\s*"
        r"[\"'“„«]?\s*(?P<v>[^\s\"'“”«»]{6,})", re.IGNORECASE), 0.8),
]


# --- Special categories (GDPR Art. 9): small multilingual lexicon ------------------------
# A lexicon will never be complete. It catches the common cases and is measured in the eval;
# the gaps are documented instead of hidden.

MEDICAL_TERMS = [
    # de
    "Diabetes", "Depression", "Depressionen", "Burnout", "Burn-out", "Krebs", "Krebserkrankung",
    "Asthma", "Epilepsie", "HIV-positiv", "schwanger", "Schwangerschaft", "Migräne",
    "Angststörung", "bipolare Störung", "Multiple Sklerose", "Long Covid", "Bandscheibenvorfall",
    "Chemotherapie",
    # en
    "diabetes", "depression", "burnout", "cancer", "asthma", "epilepsy", "HIV", "pregnant",
    "pregnancy", "migraine", "anxiety disorder", "bipolar disorder", "multiple sclerosis",
    "long covid", "herniated disc", "chemotherapy",
    # fr
    "diabète", "dépression", "burn-out", "asthme", "épilepsie", "VIH", "enceinte", "grossesse",
    "trouble anxieux", "trouble bipolaire", "sclérose en plaques", "hernie discale",
    "chimiothérapie",
]


def build_custom_recognizers(language: str,
                             company_terms: dict[str, list[str]]) -> list[EntityRecognizer]:
    recognizers: list[EntityRecognizer] = [
        GroupPatternRecognizer("EMAIL_ADDRESS", [EMAIL_FALLBACK_PATTERN], language),
        GroupPatternRecognizer("FR_NIR", [FR_NIR_PATTERN], language),
        GroupPatternRecognizer("DATE_OF_BIRTH", [DOB_PATTERN], language),
        GroupPatternRecognizer("ADDRESS", ADDRESS_PATTERNS, language),
        GroupPatternRecognizer("SECRET", SECRET_PATTERNS, language),
        PatternRecognizer(supported_entity="MEDICAL_CONDITION", supported_language=language,
                          deny_list=MEDICAL_TERMS, deny_list_score=0.7,
                          name=f"MEDICAL_CONDITION_{language}"),
    ]
    for entity, terms in company_terms.items():
        if terms:
            recognizers.append(PatternRecognizer(
                supported_entity=entity, supported_language=language, deny_list=terms,
                deny_list_score=0.95, name=f"{entity}_{language}"))
    return recognizers
