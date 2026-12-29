"""Generate the synthetic PII evaluation set (DE / EN / FR) -> data/eval/pii_cases.jsonl.

All people, numbers and companies are fictional. Identifiers are generated with VALID check
digits (IBAN mod 97, German tax ID ISO 7064, French NIR key, UK NINO prefix rules, Luhn), so a
miss is a real miss and not a typo in the test data.

Each case: {"id", "lang", "kind": "positive"|"negative", "text",
            "entities": [{"type", "value"}]}   (value is an exact substring of text)

Usage: uv run python eval/build_dataset.py
"""

import json
import random
import string
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "eval" / "pii_cases.jsonl"
SEED = 2026
INSTANCES_PER_TEMPLATE = 5

rng = random.Random(SEED)


# --- identifiers with valid check digits ----------------------------------------------------

def _iban(country: str, bban: str) -> str:
    rearranged = bban + country + "00"
    num = "".join(str(int(c, 36)) for c in rearranged)
    check = 98 - int(num) % 97
    raw = f"{country}{check:02d}{bban}"
    return " ".join(raw[i:i + 4] for i in range(0, len(raw), 4))


def iban(country: str) -> str:
    d = lambda n: "".join(rng.choice(string.digits) for _ in range(n))
    if country == "DE":
        return _iban("DE", d(8) + d(10))
    if country == "FR":
        return _iban("FR", d(5) + d(5) + d(11) + d(2))
    return _iban("GB", "".join(rng.choice(string.ascii_uppercase) for _ in range(4)) + d(14))


def de_tax_id() -> str:
    """11 digits; in the first 10 exactly one digit appears twice; ISO 7064 MOD 11,10."""
    while True:
        digits = rng.sample(range(10), 9)
        digits.append(rng.choice(digits))
        rng.shuffle(digits)
        if digits[0] != 0:
            break
    product = 10
    for d in digits:
        s = (d + product) % 10 or 10
        product = (s * 2) % 11
    check = (11 - product) % 10
    return "".join(map(str, digits)) + str(check)


def fr_nir() -> str:
    sex = rng.choice("12")
    body = f"{sex}{rng.randint(60, 99):02d}{rng.randint(1, 12):02d}{rng.randint(1, 95):02d}" \
           f"{rng.randint(1, 999):03d}{rng.randint(1, 999):03d}"
    key = 97 - int(body) % 97
    b = body
    return f"{b[0]} {b[1:3]} {b[3:5]} {b[5:7]} {b[7:10]} {b[10:13]} {key:02d}"


def uk_nino() -> str:
    first = [c for c in string.ascii_uppercase if c not in "DFIQUV"]
    second = [c for c in string.ascii_uppercase if c not in "DFIOQUV"]
    while True:
        prefix = rng.choice(first) + rng.choice(second)
        if prefix not in {"BG", "GB", "KN", "NK", "NT", "TN", "ZZ"}:
            break
    n = "".join(rng.choice(string.digits) for _ in range(6))
    return f"{prefix} {n[0:2]} {n[2:4]} {n[4:6]} {rng.choice('ABCD')}"


CARDS = ["4111 1111 1111 1111", "5555 5555 5555 4444", "4012 8888 8888 1881"]  # Luhn-valid test cards


def api_key() -> str:
    kind = rng.choice(["sk", "ghp", "aws"])
    alnum = string.ascii_letters + string.digits
    if kind == "sk":
        return "sk-" + "".join(rng.choice(alnum) for _ in range(32))
    if kind == "ghp":
        return "ghp_" + "".join(rng.choice(alnum) for _ in range(36))
    return "AKIA" + "".join(rng.choice(string.ascii_uppercase + string.digits) for _ in range(16))


def password() -> str:
    words = ["Sonne", "Winter", "Falke", "Lumen", "Orbit", "Cedar", "Rivage", "Atlas"]
    return f"{rng.choice(words)}{rng.choice('!#$%&*')}{rng.randint(10, 9999)}"


# --- language-specific values -------------------------------------------------------------

NAMES = {
    "de": ["Anna Weber", "Lukas Schneider", "Sophie Becker", "Jonas Hoffmann", "Marie Schulz",
           "Felix Wagner", "Lena Fischer", "Paul Zimmermann", "Hannah Krüger", "Maximilian Braun"],
    "en": ["James Carter", "Emily Clarke", "Oliver Bennett", "Charlotte Hughes", "Harry Walsh",
           "Amelia Turner", "George Mitchell", "Isla Morgan", "Jack Robinson", "Grace Patel"],
    "fr": ["Camille Dubois", "Lucas Moreau", "Léa Fontaine", "Hugo Lefèvre", "Chloé Girard",
           "Antoine Mercier", "Manon Rousseau", "Théo Lambert", "Inès Garnier", "Julien Faure"],
}

ADDRESSES = {
    "de": ["Lindenstraße {n}, 10115 Berlin", "Bahnhofstraße {n}, 20095 Hamburg",
           "Goethestraße {n}, 80336 München", "Karl-Marx-Allee {n}, 10178 Berlin",
           "Schillerweg {n}, 04109 Leipzig", "Rheinufer {n}, 50667 Köln"],
    "en": ["{n} Baker Street, London NW1 6XE", "{n} Station Road, Manchester M1 2AB",
           "{n} Church Lane, Bristol BS1 4DJ", "{n} Kings Road, Leeds LS1 3AB",
           "{n} Victoria Avenue, Cardiff CF10 1AA"],
    "fr": ["{n} rue de la République, 69002 Lyon", "{n} avenue Victor Hugo, 75116 Paris",
           "{n} boulevard Saint-Michel, 75005 Paris", "{n} place Bellecour, 69002 Lyon",
           "{n} rue des Lilas, 33000 Bordeaux"],
}

PHONES = {  # fictional / drama ranges where they exist
    "de": lambda: f"+49 30 {rng.randint(2000000, 9999999)}",
    "en": lambda: f"07700 900{rng.randint(100, 999)}",
    "fr": lambda: f"06 {rng.randint(10, 99)} {rng.randint(10, 99)} {rng.randint(10, 99)} {rng.randint(10, 99)}",
}

MONTHS = {
    "de": ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September",
           "Oktober", "November", "Dezember"],
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"],
    "fr": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
           "octobre", "novembre", "décembre"],
}


def dob(lang: str) -> str:
    d, m, y = rng.randint(1, 28), rng.randint(1, 12), rng.randint(1960, 2002)
    if rng.random() < 0.5:
        return {"de": f"{d:02d}.{m:02d}.{y}", "en": f"{d:02d}/{m:02d}/{y}", "fr": f"{d:02d}/{m:02d}/{y}"}[lang]
    month = MONTHS[lang][m - 1]
    return {"de": f"{d}. {month} {y}", "en": f"{d} {month} {y}", "fr": f"{d} {month} {y}"}[lang]


MEDICAL = {
    "de": ["Migräne", "Bandscheibenvorfall", "Depression", "Long Covid", "Burnout"],
    "en": ["migraine", "depression", "long covid", "burnout", "asthma"],
    "fr": ["hernie discale", "dépression", "burn-out", "sclérose en plaques", "asthme"],
}

CUSTOMERS = ["Brightwater Logistics", "Helvion AG", "Maison Carrel", "Nordvik Energy",
             "Ostara Pharma", "Valcourt & Fils"]
PROJECTS = {"de": ["Projekt Nightjar", "Aurora Ledger", "Kestrel 2"],
            "en": ["Project Nightjar", "Aurora Ledger", "Kestrel 2"],
            "fr": ["Projet Nightjar", "Aurora Ledger", "Kestrel 2"]}


def email_for(name: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    first, last = ascii_name.lower().split()[0], ascii_name.lower().split()[-1]
    return f"{first}.{last}@{rng.choice(['lumora-group.example', 'mail.example'])}"


# --- templates ------------------------------------------------------------------------------
# Slot -> entity type. {person2} is a second, different person.

SLOT_TYPES = {
    "person": "PERSON", "person2": "PERSON", "email": "EMAIL_ADDRESS", "phone": "PHONE_NUMBER",
    "iban": "IBAN_CODE", "address": "ADDRESS", "dob": "DATE_OF_BIRTH", "tax_id": "DE_TAX_ID",
    "nir": "FR_NIR", "nino": "UK_NINO", "card": "CREDIT_CARD", "medical": "MEDICAL_CONDITION",
    "customer": "CUSTOMER", "project": "PROJECT_CODENAME", "secret": "SECRET",
    "password": "SECRET",
}

TEMPLATES = {
    "de": [
        "Hallo, mein Name ist {person} und ich arbeite im Vertrieb. Bitte schick die Unterlagen an {email}.",
        "Kannst du {person} zurückrufen? Die Nummer ist {phone}.",
        "Bitte überweise die Reisekosten auf mein Konto, IBAN {iban}.",
        "Meine neue Adresse ab März: {address}. Bitte im HR-System ändern.",
        "{person}, geboren am {dob}, fängt am Montag bei uns an.",
        "Für die Lohnabrechnung: meine Steuer-ID ist {tax_id}.",
        "Ich bin diese Woche krankgeschrieben wegen {medical}. Viele Grüße, {person}",
        "Fasse den Stand von {project} für den Kunden {customer} zusammen.",
        "Der API-Key für das Staging ist {secret}, bitte nicht weitergeben.",
        "Mein Passwort lautet {password}, kannst du mich im VPN freischalten?",
        "Kreditkarte für die Hotelbuchung: {card}.",
        "Bitte schreib eine freundliche Absage an {person} von {customer}, Kontakt {email}.",
    ],
    "en": [
        "Hi, my name is {person} and I work in sales. Please send the documents to {email}.",
        "Could you call {person} back? The number is {phone}.",
        "Please wire the travel refund to my account, IBAN {iban}.",
        "My new address from March: {address}. Please update the HR system.",
        "{person} (date of birth: {dob}) joins the London office next week.",
        "For payroll: my national insurance number is {nino}.",
        "I'm off sick this week because of {medical}. Best, {person}",
        "Summarise the status of {project} for our client {customer}.",
        "The staging API key is {secret}, please don't share it.",
        "My password is {password}, can you unlock my VPN access?",
        "Credit card for the hotel booking: {card}.",
        "Please draft a polite rejection to {person} at {customer}, contact {email}.",
    ],
    "fr": [
        "Bonjour, je m'appelle {person} et je travaille aux ventes. Merci d'envoyer les documents à {email}.",
        "Peux-tu rappeler {person} ? Son numéro est le {phone}.",
        "Merci de virer le remboursement sur mon compte, IBAN {iban}.",
        "Ma nouvelle adresse à partir de mars : {address}. Merci de mettre à jour le SIRH.",
        "{person}, née le {dob}, rejoint l'équipe lundi.",
        "Pour la paie : mon numéro de sécurité sociale est le {nir}.",
        "Je suis en arrêt maladie cette semaine (diagnostic : {medical}). Cordialement, {person}",
        "Résume l'état du {project} pour le client {customer}.",
        "La clé API de staging est {secret}, merci de ne pas la partager.",
        "Mon mot de passe est {password}, peux-tu débloquer mon accès VPN ?",
        "Carte bancaire pour la réservation d'hôtel : {card}.",
        "Merci de rédiger un refus poli à {person} de {customer}, contact {email}.",
    ],
}

# No sensitive data, but traps for false positives (dates, cities, zodiac "Krebs", "Bluefin" tuna).
NEGATIVES = {
    "de": [
        "Wie viele Urlaubstage habe ich bei einer 4-Tage-Woche?",
        "Das Teammeeting ist am 03.04.2026 um 10 Uhr im Büro Berlin.",
        "Die Rechnung RE-2026-00417 über 1.250,00 € ist noch offen.",
        "Mein Sternzeichen ist Krebs, passt das zum Horoskop für das Teamevent?",
        "Darf ich zwei Wochen aus Lissabon arbeiten?",
        "Bitte bestell Bluefin-Thunfisch für das Sommerfest.",
    ],
    "en": [
        "How many vacation days do I get with a four-day week?",
        "The team meeting is on 03/04/2026 at 10am in the Manchester office.",
        "Invoice INV-2026-00417 for £1,250.00 is still unpaid.",
        "Can I work from Lisbon for two weeks?",
        "What is the policy for train travel longer than four hours?",
        "Please order bluefin tuna for the summer party.",
    ],
    "fr": [
        "Combien de jours de congé ai-je avec une semaine de quatre jours ?",
        "La réunion d'équipe a lieu le 03/04/2026 à 10h au bureau de Lyon.",
        "La facture FA-2026-00417 de 1 250,00 € est toujours impayée.",
        "Puis-je travailler depuis Lisbonne pendant deux semaines ?",
        "Quelle est la règle pour les trajets en train de plus de quatre heures ?",
        "Merci de commander du thon Bluefin pour la fête d'été.",
    ],
}


def fill(template: str, lang: str) -> tuple[str, list[dict]]:
    names = rng.sample(NAMES[lang], 2)
    values = {
        "person": names[0], "person2": names[1],
        "email": email_for(names[0]), "phone": PHONES[lang](),
        "iban": iban(rng.choice(["DE", "FR", "GB"])),
        "address": rng.choice(ADDRESSES[lang]).format(n=rng.randint(1, 120)),
        "dob": dob(lang), "tax_id": de_tax_id(), "nir": fr_nir(), "nino": uk_nino(),
        "card": rng.choice(CARDS), "medical": rng.choice(MEDICAL[lang]),
        "customer": rng.choice(CUSTOMERS), "project": rng.choice(PROJECTS[lang]),
        "secret": api_key(), "password": password(),
    }
    text = template.format(**values)
    slots = [s for s in SLOT_TYPES if "{" + s + "}" in template]
    entities = [{"type": SLOT_TYPES[s], "value": values[s]} for s in slots]
    for e in entities:
        assert e["value"] in text
    return text, entities


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    cases = []
    for lang in ("de", "en", "fr"):
        for t_idx, template in enumerate(TEMPLATES[lang]):
            for i in range(INSTANCES_PER_TEMPLATE):
                text, entities = fill(template, lang)
                cases.append({"id": f"{lang}-t{t_idx:02d}-{i}", "lang": lang, "kind": "positive",
                              "text": text, "entities": entities})
        for n_idx, text in enumerate(NEGATIVES[lang]):
            cases.append({"id": f"{lang}-neg{n_idx:02d}", "lang": lang, "kind": "negative",
                          "text": text, "entities": []})
    with OUT.open("w", encoding="utf-8") as f:
        for c in cases:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    n_ent = sum(len(c["entities"]) for c in cases)
    print(f"Wrote {len(cases)} cases ({n_ent} entities) to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
