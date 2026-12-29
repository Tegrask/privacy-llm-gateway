"""Send one DE / EN / FR request through the running gateway with the plain OpenAI SDK.

Usage: uv run python scripts/demo.py   (gateway must run on localhost:8000)
"""

from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed-yet")

PROMPTS = [
    ("Schreib eine kurze, freundliche Mail an Anna Weber (anna.weber@lumora.local): "
     "Die Erstattung ihrer Reisekosten geht diese Woche auf DE89 3704 0044 0532 0130 00."),
    ("Summarise in two sentences: James Carter from Brightwater Logistics asked for a status "
     "update on Project Nightjar and wants a call on 07700 900123."),
    ("Rédige une réponse courte à Camille Dubois : son changement d'adresse vers "
     "12 rue de la République, 69002 Lyon est bien enregistré."),
    "Bitte buche das Hotel mit meiner Karte 4111 1111 1111 1111.",
]

for prompt in PROMPTS:
    print("=" * 80, "\nUSER:", prompt)
    try:
        r = client.chat.completions.create(model="gateway",
                                           messages=[{"role": "user", "content": prompt}])
        print("ASSISTANT:", r.choices[0].message.content)
        print("MASKED:", r.model_extra.get("privacy"))
    except Exception as exc:  # noqa: BLE001 - demo prints any rejection (422 blocked, 502)
        print("REJECTED:", exc)
