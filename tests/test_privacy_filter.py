import pytest

from privacy_llm_gateway.language import detect_language
from privacy_llm_gateway.policy import Action
from privacy_llm_gateway.privacy_filter import RequestBlocked
from privacy_llm_gateway.recognizers import valid_fr_nir
from privacy_llm_gateway.vault import Vault

# (text, values that must disappear, entity types that must appear)
CASES = [
    ("Hallo, ich bin Anna Weber, erreichbar unter anna.weber@lumora.local.",
     ["Anna Weber", "anna.weber@lumora.local"], {"PERSON", "EMAIL_ADDRESS"}),
    ("Bitte überweise auf DE89 3704 0044 0532 0130 00, Steuer-ID 86095742719.",
     ["DE89 3704 0044 0532 0130 00", "86095742719"], {"IBAN_CODE", "DE_TAX_ID"}),
    ("My NI number is AB 12 34 56 C and I was born on 14 March 1985.",
     ["AB 12 34 56 C", "14 March 1985"], {"UK_NINO", "DATE_OF_BIRTH"}),
    ("Mon numéro de sécurité sociale est 1 85 05 78 006 084 91, j'habite 12 rue de la Paix, 75002 Paris.",
     ["1 85 05 78 006 084 91", "12 rue de la Paix, 75002 Paris"], {"FR_NIR", "ADDRESS"}),
    ("Wie ist der Stand von Projekt Nightjar bei Helvion AG?",
     ["Nightjar", "Helvion AG"], {"PROJECT_CODENAME", "CUSTOMER"}),
]


@pytest.mark.parametrize("text,values,types", CASES)
def test_sensitive_values_are_masked(privacy_filter, text, values, types):
    res = privacy_filter.mask(text, Vault())
    for value in values:
        assert value not in res.text
    assert types <= {f.entity_type for f in res.findings}


def test_roundtrip_restores_original(privacy_filter):
    text = "Schreib Anna Weber (anna.weber@lumora.local) wegen Brightwater Logistics."
    vault = Vault()
    masked = privacy_filter.mask(text, vault).text
    assert vault.restore(masked) == text


def test_secrets_are_redacted_not_pseudonymized(privacy_filter):
    vault = Vault()
    res = privacy_filter.mask("Passwort: Winter#2024, key sk-abcdefghijklmnopqrstuvwxyz123456", vault)
    assert "Winter#2024" not in res.text and "sk-abc" not in res.text
    assert res.text.count("[REDACTED:SECRET]") == 2
    assert vault.restore(res.text) == res.text  # never restored


def test_trigger_word_stays_readable(privacy_filter):
    res = privacy_filter.mask("geboren am 03.04.1988", Vault())
    assert res.text == "geboren am <DATE_OF_BIRTH_1>"


def test_credit_card_blocks_request(privacy_filter):
    with pytest.raises(RequestBlocked) as exc:
        privacy_filter.mask_messages(
            [{"role": "user", "content": "Buche das Hotel mit 4111 1111 1111 1111."}], Vault())
    assert exc.value.entity_types == ["CREDIT_CARD"]


def test_locations_and_organizations_are_allowed(privacy_filter):
    res = privacy_filter.mask("Darf ich zwei Wochen aus Lissabon arbeiten?", Vault())
    assert res.findings == []


@pytest.mark.parametrize("text", [
    "Das Teammeeting ist am 03.04.2026 um 10 Uhr.",   # date is not a phone number
    "Viele Grüße und schönes Wochenende",            # greeting is not a person
    "Schreib eine kurze, freundliche Mail.",         # imperative is not a person
    "Rédige une réponse courte.",
    "Invoice INV-2026-00417 for £1,250.00 is still unpaid.",
])
def test_no_false_positives(privacy_filter, text):
    assert privacy_filter.mask(text, Vault()).text == text


def test_same_person_same_placeholder_across_messages(privacy_filter):
    vault = Vault()
    masked, _ = privacy_filter.mask_messages([
        {"role": "user", "content": "Bitte schreib Anna Weber eine Mail."},
        {"role": "assistant", "content": "Was soll ich Anna Weber schreiben?"},
    ], vault)
    assert "<PERSON_1>" in masked[0]["content"] and "<PERSON_1>" in masked[1]["content"]


def test_findings_contain_no_original_text(privacy_filter):
    res = privacy_filter.mask("Ich bin Anna Weber.", Vault())
    assert "Anna" not in repr(res.findings)
    assert all(f.action is Action.PSEUDONYMIZE for f in res.findings)


def test_fr_nir_checksum():
    assert valid_fr_nir("1 85 05 78 006 084 91")
    assert not valid_fr_nir("1 85 05 78 006 084 36")
    assert valid_fr_nir("2 69 05 2A 123 456 " + f"{97 - int('2690519123456') % 97:02d}")


@pytest.mark.parametrize("text,lang", [
    ("Wie viele Urlaubstage habe ich?", "de"),
    ("The staging API key is AKIARXPGRUOAJVTTFLFG, please don't share it.", "en"),
    ("Combien de jours de congé ai-je ?", "fr"),
])
def test_language_detection(text, lang):
    assert detect_language(text) == lang
