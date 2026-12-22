from dataclasses import dataclass


@dataclass(frozen=True)
class SuryaModelSpec:
    """Original Surya AI model tier definition (keeps underlying provider decoupled)."""

    model_id: str
    display_name: str
    tier: str
    tagline: str
    price_inr: int
    price_paise: int
    duration_days: int
    monthly_message_limit: int
    daily_image_limit: int
    max_context_messages: int
    allow_tools: bool
    allow_vision: bool
    temperature: float


SURYA_MODELS: dict[str, SuryaModelSpec] = {
    "surya-mini": SuryaModelSpec(
        model_id="surya-mini",
        display_name="Surya Mini",
        tier="free",
        tagline="Fast everyday AI for quick Q&A, study, and short notes.",
        price_inr=0,
        price_paise=0,
        duration_days=0,
        monthly_message_limit=15,
        daily_image_limit=20,
        max_context_messages=12,
        allow_tools=True,
        allow_vision=False,
        temperature=0.6,
    ),
    "surya-core": SuryaModelSpec(
        model_id="surya-core",
        display_name="Surya Core",
        tier="plus",
        tagline="Balanced intelligence with document RAG, web search, and long context.",
        price_inr=299,
        price_paise=29900,
        duration_days=30,
        monthly_message_limit=500,
        daily_image_limit=40,
        max_context_messages=30,
        allow_tools=True,
        allow_vision=True,
        temperature=0.7,
    ),
    "surya-ultra": SuryaModelSpec(
        model_id="surya-ultra",
        display_name="Surya Ultra",
        tier="pro",
        tagline="Flagship Surya AI for deep reasoning, Python execution, vision, and priority limits.",
        price_inr=799,
        price_paise=79900,
        duration_days=30,
        monthly_message_limit=5000,
        daily_image_limit=100,
        max_context_messages=60,
        allow_tools=True,
        allow_vision=True,
        temperature=0.7,
    ),
}

DEFAULT_MODEL_ID = "surya-mini"
TIER_ORDER = {"free": 0, "plus": 1, "pro": 2}


def get_model_spec(model_id: str | None) -> SuryaModelSpec:
    """Return a valid SuryaModelSpec, falling back to DEFAULT_MODEL_ID."""
    key = (model_id or DEFAULT_MODEL_ID).strip().lower()
    if key not in SURYA_MODELS:
        raise ValueError(f"Unknown Surya AI model '{model_id}'.")
    return SURYA_MODELS[key]


def plan_allows_model(active_tier: str, target_model: SuryaModelSpec) -> bool:
    """Return True if the user's active subscription tier unlocks `target_model`."""
    return TIER_ORDER.get(active_tier, 0) >= TIER_ORDER.get(target_model.tier, 0)
