"""Detect whether a text is German, English or French (needed to pick the spaCy model)."""

import re
from functools import lru_cache

from lingua import Language, LanguageDetectorBuilder

_LINGUA = {"de": Language.GERMAN, "en": Language.ENGLISH, "fr": Language.FRENCH}
_CODES = {v: k for k, v in _LINGUA.items()}


@lru_cache(maxsize=4)
def _detector(languages: tuple[str, ...]):
    return LanguageDetectorBuilder.from_languages(*(_LINGUA[l] for l in languages)).build()


# Tokens that carry no language signal but confuse the detector: anything with a digit,
# @ or URL characters, very long strings (keys, tokens, hashes) and long all-caps tokens
# (an AWS key like AKIARXPGRUOAJVTTFLFG tipped an English sentence to German, 0.499 vs 0.495).
_NOISE = re.compile(r"\S*[\d@/\\_=]\S*|\S{25,}|\b[A-Z]{8,}\b")


def detect_language(text: str, languages: tuple[str, ...] = ("de", "en", "fr"),
                    default: str = "en") -> str:
    """Best guess among the supported languages; `default` for empty or undecidable text.

    Measured: "Hi, this is James Carter ... password is Sunset!2024 and the key sk-abc..."
    was detected as German (0.99) because of the key. Without the noise tokens: English (0.78).
    """
    cleaned = _NOISE.sub(" ", text)
    if not cleaned.strip():
        return default
    lang = _detector(languages).detect_language_of(cleaned)
    return _CODES.get(lang, default) if lang else default
