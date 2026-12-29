from privacy_llm_gateway.vault import Vault


def test_same_value_same_placeholder():
    v = Vault()
    assert v.placeholder_for("PERSON", "Anna Weber") == "<PERSON_1>"
    assert v.placeholder_for("PERSON", "anna  weber") == "<PERSON_1>"
    assert v.placeholder_for("PERSON", "Jonas Hoffmann") == "<PERSON_2>"


def test_iban_formatting_is_normalized():
    v = Vault()
    a = v.placeholder_for("IBAN_CODE", "DE89 3704 0044 0532 0130 00")
    b = v.placeholder_for("IBAN_CODE", "DE89370400440532013000")
    assert a == b


def test_restore_roundtrip_and_tolerance():
    v = Vault()
    for i in range(1, 11):
        v.placeholder_for("PERSON", f"Person Nummer{i}")
    # <PERSON_10> must not be restored as "<PERSON_1>" + "0"; missing brackets are tolerated.
    text = "<PERSON_10> and PERSON_1 met <PERSON_2>."
    assert v.restore(text) == "Person Nummer10 and Person Nummer1 met Person Nummer2."


def test_restore_ignores_unknown_placeholders():
    v = Vault()
    v.placeholder_for("PERSON", "Anna Weber")
    assert v.restore("<PERSON_7> wrote to <PERSON_1>") == "<PERSON_7> wrote to Anna Weber"


def test_scrub_removes_originals():
    v = Vault()
    v.placeholder_for("EMAIL_ADDRESS", "anna.weber@lumora.local")
    assert v.scrub("mail anna.weber@lumora.local now") == "mail <EMAIL_ADDRESS_1> now"
