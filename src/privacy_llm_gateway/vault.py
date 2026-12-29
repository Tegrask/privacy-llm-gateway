"""Reversible pseudonymization: original value <-> placeholder, scoped to one request.

The vault lives only in memory for the duration of a request. It is never logged or
traced, so the original values never leave the gateway process.
"""

import re
from collections import defaultdict

PLACEHOLDER_RE = re.compile(r"<([A-Z][A-Z_]*?)_(\d+)>")


def _normalize(entity_type: str, value: str) -> str:
    """The same person written twice must get the same placeholder."""
    v = " ".join(value.split()).casefold()
    if entity_type in {"IBAN_CODE", "PHONE_NUMBER", "DE_TAX_ID", "FR_NIR", "UK_NINO",
                       "CREDIT_CARD"}:
        v = re.sub(r"[\s\-/.()]", "", v)
    return v


class Vault:
    def __init__(self) -> None:
        self._by_value: dict[tuple[str, str], str] = {}
        self._originals: dict[str, str] = {}
        self._counters: defaultdict[str, int] = defaultdict(int)

    def placeholder_for(self, entity_type: str, value: str) -> str:
        key = (entity_type, _normalize(entity_type, value))
        if key not in self._by_value:
            self._counters[entity_type] += 1
            placeholder = f"<{entity_type}_{self._counters[entity_type]}>"
            self._by_value[key] = placeholder
            self._originals[placeholder] = value  # first surface form wins
        return self._by_value[key]

    def restore(self, text: str) -> str:
        """Put original values back. Tolerates models that drop the angle brackets."""
        if not self._originals:
            return text
        # Longest first, so PERSON_10 is not partly replaced by PERSON_1.
        names = sorted((p[1:-1] for p in self._originals), key=len, reverse=True)
        pattern = re.compile(r"<?\b(" + "|".join(map(re.escape, names)) + r")\b>?")
        return pattern.sub(lambda m: self._originals[f"<{m.group(1)}>"], text)

    def scrub(self, text: str) -> str:
        """Safety net: replace any original value that is still present by its placeholder.

        Used on everything that is sent to the tracing backend, in case a code path ever
        hands it unmasked text (e.g. the restored answer by mistake).
        """
        for placeholder, original in sorted(self._originals.items(),
                                            key=lambda kv: len(kv[1]), reverse=True):
            text = text.replace(original, placeholder)
        return text

    def __len__(self) -> int:
        return len(self._originals)

    def counts(self) -> dict[str, int]:
        return dict(self._counters)


_TAIL_LT = re.compile(r"<[A-Z_0-9]*$")
_TAIL_BARE = re.compile(r"\b[A-Z][A-Z_]*_?\d*$")


class StreamRestorer:
    """Restore placeholders in a streamed answer.

    A placeholder can arrive split over several deltas ("<PER", "SON_", "1>"). Text that could
    still become a placeholder is held back until the next delta decides it; everything else
    is restored and released immediately, so the user sees tokens without delay.
    """

    def __init__(self, vault: Vault):
        self.vault = vault
        self._buf = ""

    def feed(self, delta: str) -> str:
        self._buf += delta
        m = _TAIL_LT.search(self._buf) or _TAIL_BARE.search(self._buf)
        cut = m.start() if m else len(self._buf)
        out, self._buf = self._buf[:cut], self._buf[cut:]
        return self.vault.restore(out)

    def flush(self) -> str:
        out, self._buf = self.vault.restore(self._buf), ""
        return out
