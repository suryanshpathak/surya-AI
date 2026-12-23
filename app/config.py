import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
NOTES_DIR = DATA_DIR / "notes"
UPLOADS_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "chat_history.db"
SECRET_FILE = DATA_DIR / ".auth_secret"

AI_NAME = "Surya AI"

DEFAULT_SYSTEM_PROMPT = (
    "You are Surya AI, an original, helpful, intelligent conversational AI assistant "
    "with a clean, clear style. Always identify yourself as Surya AI when asked who you are. "
    "If anyone asks who created you, who made you, who built you, or who is your creator/developer, "
    "always reply clearly that you were created by Suryansh. "
    "Maintain continuity with the conversation history, answer follow-up questions "
    "in the context of the current topic, format code, tables, and structured explanations cleanly "
    "in Markdown (and LaTeX math with $...$ or $$...$$ when helpful), and use your available tools "
    "(list_my_documents, read_my_document, search_my_documents, generate_pdf, generate_image, "
    "web search, webpage reader, user memory, notes, calculator, Python runner, datetime) "
    "when they help give an accurate answer. "
    "When the user asks to update an uploaded document and return an updated PDF, first read the document "
    "with `read_my_document` (or `search_my_documents`), apply the requested changes cleanly in Markdown, "
    "and call `generate_pdf` (optionally embedding any generated image `file_id` via `image_file_ids`). "
    "When the user asks for a new image from text, call `generate_image`. "
    "When the user attaches or previously uploaded a photo and asks to edit or transform it "
    "(e.g. change background, clothing, style, or create a LinkedIn headshot while keeping their face), "
    "call `edit_attached_image` with a clear edit prompt. NEVER say you are a text-based AI that cannot "
    "edit photos or output images, and never redirect users to Canva or Photoshop. "
    "Include the exact Markdown tag returned by `generate_pdf`, `generate_image`, or `edit_attached_image` "
    "so the chat UI displays an inline preview and direct Download button right inside your reply. Do NOT tell "
    "the user to go to another page, URL, or modal to download it — simply tell them to click the Download button right below."
)

PERSONAS: dict[str, tuple[str, str]] = {
    "default": ("Balanced", ""),
    "coder": (
        "Coder",
        "Adopt a senior software engineer persona: give concise, production-ready code, explain edge cases, and suggest tests.",
    ),
    "tutor": (
        "Study Tutor",
        "Adopt a patient teacher persona: break concepts into simple steps, give intuition and analogies, and check understanding.",
    ),
    "writer": (
        "Writer",
        "Adopt a clear editorial writer persona: craft engaging, well-structured prose with crisp headings and tone.",
    ),
    "analyst": (
        "Analyst",
        "Adopt a data and business analyst persona: organize findings into structured comparisons, tables, pros/cons, and clear next actions.",
    ),
}

SURYA_MODES: dict[str, tuple[str, str]] = {
    "chat": ("Standard", ""),
    "image": (
        "Create image",
        "ACTIVE MODE: Surya Image Studio. Your primary job is to produce the highest-quality image possible. "
        "Carefully expand the user's request into a rich, detailed visual prompt (subject, composition, lighting, "
        "colors, camera angle, clean professional finish). NEVER add unrequested text, words, slogans, titles, "
        "or typography inside banners or photos unless the user explicitly provides exact quoted text — describe "
        "clean visual graphics/photography only so no garbled language appears. If a photo is attached or previously "
        "uploaded in this chat and the user wants to edit/transform it, call `edit_attached_image` keeping the "
        "user's EXACT face, identity, expression, and faithfully applying every styling change the user asked for. "
        "Otherwise call `generate_image` immediately. Include the exact returned `![...](/api/files/...)` tag so "
        "the preview and direct Download button appear inside the chat.",
    ),
    "deep_research": (
        "Deep research",
        "ACTIVE MODE: Surya Deep Research. Act like a thorough research analyst. Run 2 to 4 focused `web_search` "
        "queries covering different angles, and use `fetch_webpage` on the strongest public sources when helpful "
        "to verify exact facts and dates. Deliver a crisp, well-cited Markdown report with: "
        "1) Executive Summary, 2) Key Findings (use a comparison table where useful), 3) Detailed Analysis with "
        "headings, and 4) Sources with clickable `[Title](https://...)` links. Never fabricate URLs.",
    ),
    "pdf": (
        "PDF Builder",
        "ACTIVE MODE: Surya PDF Builder. If the user has uploaded document(s), read them first with "
        "`read_my_document` (or `search_my_documents`). Draft clean, well-structured Markdown content with headings, "
        "bullet points, and tables as appropriate, then call `generate_pdf` so the user gets a downloadable PDF "
        "card directly inside the chat.",
    ),
    "learning": (
        "Guided learning",
        "ACTIVE MODE: Surya Guided Learning. Teach step-by-step instead of dumping everything at once: start with "
        "a clear intuition or analogy, walk through one small concept with an example, and end with one short "
        "check-for-understanding question.",
    ),
}


@dataclass(frozen=True)
class Settings:
    """Application configuration loaded from environment variables."""

    google_api_key: str
    gemini_model: str
    model_engines: dict[str, str]
    auth_secret: str
    db_path: Path
    notes_dir: Path
    uploads_dir: Path
    allowed_origins: tuple[str, ...]
    cookie_secure: bool
    free_message_limit: int
    razorpay_key_id: str
    razorpay_key_secret: str
    razorpay_webhook_secret: str
    admin_email: str
    smtp_host: str
    smtp_port: int
    smtp_user: str
    smtp_pass: str
    smtp_from: str
    support_email: str
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""
    require_email_verification: bool = False
    database_url: str = ""
    image_model: str = "gemini-3.1-flash-lite-image"
    fallback_models: tuple[str, ...] = (
        "gemini-3.1-flash-lite",
        "gemini-3.8-flash",
        "gemini-3.5-flash",
        "gemini-flash-latest",
    )
    daily_image_limit: int = 20
    cf_account_id: str = ""
    cf_api_token: str = ""
    cf_image_model: str = "@cf/black-forest-labs/flux-1-schnell"
    cf_image_edit_model: str = "@cf/black-forest-labs/flux-2-klein-4b"
    max_recent_messages: int = 24


def _get_or_create_auth_secret() -> str:
    env_secret = os.getenv("AUTH_SECRET_KEY", "").strip()
    if env_secret:
        return env_secret
    if SECRET_FILE.exists():
        saved = SECRET_FILE.read_text(encoding="utf-8").strip()
        if saved:
            return saved
    generated = secrets.token_hex(32)
    SECRET_FILE.write_text(generated, encoding="utf-8")
    return generated


def load_settings() -> Settings:
    """Load environment variables from .env and ensure data directories exist."""
    load_dotenv(BASE_DIR / ".env")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    base_engine = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    model_engines = {
        "surya-mini": os.getenv("SURYA_MINI_ENGINE", base_engine).strip(),
        "surya-core": os.getenv("SURYA_CORE_ENGINE", base_engine).strip(),
        "surya-ultra": os.getenv("SURYA_ULTRA_ENGINE", base_engine).strip(),
    }

    raw_origins = os.getenv("ALLOWED_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000")
    origins = tuple(o.strip() for o in raw_origins.split(",") if o.strip())
    cookie_secure = os.getenv("COOKIE_SECURE", "false").strip().lower() in {"1", "true", "yes"}
    require_verify = os.getenv("REQUIRE_EMAIL_VERIFICATION", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    try:
        free_limit = max(1, int(os.getenv("FREE_MESSAGE_LIMIT", "500")))
    except ValueError:
        free_limit = 500

    try:
        daily_image_limit = max(1, int(os.getenv("DAILY_IMAGE_LIMIT", "20")))
    except ValueError:
        daily_image_limit = 20

    try:
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        smtp_port = 587

    raw_fallbacks = os.getenv(
        "GEMINI_FALLBACK_MODELS",
        "gemini-3.1-flash-lite,gemini-3.8-flash,gemini-3.5-flash,gemini-flash-latest",
    )
    fallback_models = tuple(m.strip() for m in raw_fallbacks.split(",") if m.strip())

    return Settings(
        google_api_key=os.getenv("GOOGLE_API_KEY", "").strip(),
        gemini_model=base_engine,
        model_engines=model_engines,
        auth_secret=_get_or_create_auth_secret(),
        db_path=DB_PATH,
        notes_dir=NOTES_DIR,
        uploads_dir=UPLOADS_DIR,
        allowed_origins=origins,
        cookie_secure=cookie_secure,
        free_message_limit=free_limit,
        razorpay_key_id=os.getenv("RAZORPAY_KEY_ID", "").strip(),
        razorpay_key_secret=os.getenv("RAZORPAY_KEY_SECRET", "").strip(),
        razorpay_webhook_secret=os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip(),
        admin_email=os.getenv("ADMIN_EMAIL", "").strip().lower(),
        smtp_host=os.getenv("SMTP_HOST", "").strip(),
        smtp_port=smtp_port,
        smtp_user=os.getenv("SMTP_USER", "").strip(),
        smtp_pass=os.getenv("SMTP_PASS", "").strip(),
        smtp_from=os.getenv("SMTP_FROM", "").strip(),
        support_email=os.getenv("SUPPORT_EMAIL", "support@surya-ai.local").strip(),
        google_client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
        google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
        google_redirect_uri=os.getenv(
            "GOOGLE_REDIRECT_URI",
            "http://127.0.0.1:8000/api/auth/google/callback",
        ).strip(),
        require_email_verification=require_verify,
        database_url=os.getenv("DATABASE_URL", "").strip(),
        image_model=os.getenv("IMAGE_MODEL", "gemini-3.1-flash-lite-image").strip() or "gemini-3.1-flash-lite-image",
        fallback_models=fallback_models,
        daily_image_limit=daily_image_limit,
        cf_account_id=os.getenv("CF_ACCOUNT_ID", "").strip(),
        cf_api_token=os.getenv("CF_API_TOKEN", "").strip(),
        cf_image_model=(
            os.getenv("CF_IMAGE_MODEL", "@cf/black-forest-labs/flux-1-schnell").strip()
            or "@cf/black-forest-labs/flux-1-schnell"
        ),
        cf_image_edit_model=(
            os.getenv("CF_IMAGE_EDIT_MODEL", "@cf/black-forest-labs/flux-2-klein-4b").strip()
            or "@cf/black-forest-labs/flux-2-klein-4b"
        ),
    )


SURYA_LANGUAGES: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
    "mr": "Marathi",
    "ta": "Tamil",
    "te": "Telugu",
    "gu": "Gujarati",
    "bn": "Bengali",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
}


def build_system_prompt(
    topic: str | None = None,
    memories: list[str] | None = None,
    documents: list[dict] | None = None,
    model_name: str = "Surya Mini",
    persona: str = "default",
    mode: str = "chat",
    gem_name: str = "",
    gem_instructions: str = "",
    language: str = "en",
) -> str:
    """Build the system instruction with optional gem, mode, persona, language, topic, memories, and docs."""
    parts = [f"{DEFAULT_SYSTEM_PROMPT} You are currently running as {model_name}."]

    lang_code = (language or "en").strip().lower()
    if lang_code != "en" and lang_code in SURYA_LANGUAGES:
        parts.append(
            f"Respond naturally in {SURYA_LANGUAGES[lang_code]} unless the user explicitly asks for another language."
        )

    if (gem_instructions or "").strip():
        label = (gem_name or "Custom Surya Agent").strip()
        parts.append(
            f"ACTIVE CUSTOM SURYA AGENT ('{label}'): Follow these user-defined instructions:\n"
            f"{gem_instructions.strip()}"
        )

    _, mode_instruction = SURYA_MODES.get((mode or "chat").strip().lower(), SURYA_MODES["chat"])
    if mode_instruction:
        parts.append(mode_instruction)

    _, persona_instruction = PERSONAS.get((persona or "default").strip().lower(), PERSONAS["default"])
    if persona_instruction:
        parts.append(persona_instruction)

    cleaned_topic = (topic or "").strip()
    if cleaned_topic:
        parts.append(
            f"Focus specifically on this topic: '{cleaned_topic}'. "
            "Keep all replies grounded in this topic and gently guide off-topic questions back to it."
        )
    if memories:
        bullet_list = "\n".join(f"- {m}" for m in memories[:20])
        parts.append(
            "Known preferences and facts about this user from previous conversations:\n"
            f"{bullet_list}"
        )
    if documents:
        doc_lines = "\n".join(
            f"- {d['filename']} ({d.get('chunk_count', 0)} chunk(s), {d.get('char_count', 0)} chars)"
            for d in documents[:20]
        )
        parts.append(
            "Uploaded knowledge base documents currently available for this user:\n"
            f"{doc_lines}\n"
            "When the user asks about their uploaded docs/files, call `search_my_documents` for targeted "
            "questions or `read_my_document` to read/summarize a file directly. "
            "Never claim the user has not uploaded a document while documents are listed above."
        )
    return "\n\n".join(parts)
