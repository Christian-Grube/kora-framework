"""List prices of well-known models (1.37.3), so nobody types a price list into the set-up assistant.

The amounts are the public list prices per million tokens in USD on the day named in AS_OF. They fill the price
fields of the budget where nothing is saved yet and can be overwritten there; a contract with other rates, another
currency or a model that is not in the list is entered by hand as before. A newer KORA brings a newer list.

tier: the entry is offered in the assistant, as a model for simple tasks (light) or for demanding ones (strong).
first: the one the assistant proposes.
"""
AS_OF = "2027-01-01"
CURRENCY = "USD"

MODELS = [
    {"provider": "anthropic", "id": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "tier": "light", "first": True,
     "in": 0.10, "out": 0.50, "note": "for prompts up to 100,000 tokens; longer ones cost 0.50 and 2.50"},
    {"provider": "anthropic", "id": "claude-sonnet-5-6", "label": "Claude Sonnet 5.6", "tier": "strong", "first": True, "in": 2.0, "out": 10.0},
    {"provider": "anthropic", "id": "claude-opus-5-6", "label": "Claude Opus 5.6", "tier": "strong", "in": 4.0, "out": 20.0},
    {"provider": "openai", "id": "gpt-6-luna", "label": "GPT-6 Luna", "tier": "light", "first": True, "in": 0.10, "out": 0.50},
    {"provider": "openai", "id": "gpt-6.1-terra", "label": "GPT-6.1 Terra", "tier": "light", "in": 1.0, "out": 5.0},
    {"provider": "openai", "id": "gpt-6.2-sol", "label": "GPT-6.2 Sol", "tier": "strong", "first": True, "in": 2.0, "out": 10.0},
    {"provider": "openai", "id": "gpt-6.3-astra", "label": "GPT-6.3 Astra", "tier": "strong", "in": 8.0, "out": 40.0},
    {"provider": "anthropic", "id": "claude-fable-5-2", "label": "Claude Fable 5.2", "in": 8.0, "out": 40.0},
    {"provider": "anthropic", "id": "claude-haiku-4-5", "label": "Claude Haiku 4.5", "in": 1.0, "out": 5.0},
    {"provider": "anthropic", "id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "in": 2.0, "out": 10.0},
    {"provider": "anthropic", "id": "claude-opus-5-5", "label": "Claude Opus 5.5", "in": 4.0, "out": 20.0},
]


def view() -> dict:
    """What the dashboard gets: the list, its day and its currency."""
    return {"as_of": AS_OF, "currency": CURRENCY, "models": [dict(m) for m in MODELS]}
