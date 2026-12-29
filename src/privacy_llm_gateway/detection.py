"""Build the Presidio analyzer for German, English and French."""

from functools import lru_cache

from presidio_analyzer import AnalyzerEngine, RecognizerRegistry
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_analyzer.predefined_recognizers import (
    CreditCardRecognizer,
    DeTaxIdRecognizer,
    EmailRecognizer,
    IbanRecognizer,
    PhoneRecognizer,
    SpacyRecognizer,
    UkNinoRecognizer,
)

from .recognizers import build_custom_recognizers

SPACY_MODELS = {
    "de": "de_core_news_md",
    "en": "en_core_web_md",
    "fr": "fr_core_news_md",
}

# spaCy label -> Presidio entity. German and French models use PER/LOC/ORG,
# the English model uses PERSON/GPE/LOC/ORG.
NER_MAPPING = {
    "PER": "PERSON",
    "PERSON": "PERSON",
    "LOC": "LOCATION",
    "GPE": "LOCATION",
    "ORG": "ORGANIZATION",
}

# Region codes for phone-number parsing (libphonenumber).
PHONE_REGIONS = ("DE", "FR", "GB")

# Presidio's phone context words are English only. Context nearby raises the score.
PHONE_CONTEXT = [
    "phone", "telephone", "mobile", "cell", "call", "number",
    "telefon", "tel", "handy", "mobil", "nummer", "rufnummer", "anrufen", "zurückrufen",
    "téléphone", "portable", "numéro", "appeler", "rappeler",
]


def build_analyzer(languages: list[str], company_terms: dict[str, list[str]]) -> AnalyzerEngine:
    nlp_engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": lang, "model_name": SPACY_MODELS[lang]} for lang in languages],
        "ner_model_configuration": {
            "model_to_presidio_entity_mapping": NER_MAPPING,
            "labels_to_ignore": ["MISC"],
        },
    }).create_engine()

    registry = RecognizerRegistry(supported_languages=languages)
    for lang in languages:
        # Pattern recognizers are language independent: an English e-mail can contain a
        # German IBAN. So every recognizer is registered once per language.
        registry.add_recognizer(SpacyRecognizer(
            supported_language=lang, supported_entities=["PERSON", "LOCATION", "ORGANIZATION"]))
        registry.add_recognizer(EmailRecognizer(supported_language=lang))
        registry.add_recognizer(PhoneRecognizer(supported_language=lang, context=PHONE_CONTEXT,
                                                supported_regions=PHONE_REGIONS))
        registry.add_recognizer(IbanRecognizer(supported_language=lang))
        registry.add_recognizer(CreditCardRecognizer(supported_language=lang))
        registry.add_recognizer(DeTaxIdRecognizer(supported_language=lang,
                                                  supported_entity="DE_TAX_ID"))
        registry.add_recognizer(UkNinoRecognizer(supported_language=lang))
        for recognizer in build_custom_recognizers(lang, company_terms):
            registry.add_recognizer(recognizer)

    return AnalyzerEngine(registry=registry, nlp_engine=nlp_engine, supported_languages=languages)


@lru_cache(maxsize=1)
def cached_analyzer(languages: tuple[str, ...],
                    company_terms_items: tuple[tuple[str, tuple[str, ...]], ...]) -> AnalyzerEngine:
    """Loading three spaCy models takes seconds, so the analyzer is built once per process."""
    return build_analyzer(list(languages), {k: list(v) for k, v in company_terms_items})
