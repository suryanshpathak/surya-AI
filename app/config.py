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
    "Maintain continuity with the conversation history, answer follow-up questions "
    "in the context of the current topic, format code, tables, and structured explanations cleanly "
    "in Markdown (and LaTeX math with $...$ or $$...$$ when helpful), and use your available tools "
    "(documents search, web search, webpage reader, user memory, notes, calculator, Python runner, datetime) "
    "when they help give an accurate answer."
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
        free_limit = max(1, int(os.getenv("FREE_MESSAGE_LIMIT", "15")))
    except ValueError:
        free_limit = 15

    try:
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        smtp_port = 587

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
    )


def build_system_prompt(
    topic: str | None = None,
    memories: list[str] | None = None,
    model_name: str = "Surya Mini",
    persona: str = "default",
) -> str:
    """Build the system instruction with optional persona, topic focus, and user memories."""
    parts = [f"{DEFAULT_SYSTEM_PROMPT} You are currently running as {model_name}."]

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
    return "\n\n".join(parts)
