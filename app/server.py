import html
import json
import queue
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from pydantic import BaseModel, Field

from app.agent import ProjectAgent
from app.auth import (
    AccountLockedError,
    DuplicateEmailError,
    EmailNotVerifiedError,
    TotpRequiredError,
    UserStore,
    create_access_token,
    verify_access_token,
)
from app.billing import BillingStore, RazorpayNotConfiguredError, UpgradeRequiredError
from app.config import AI_NAME, PERSONAS, SURYA_LANGUAGES, SURYA_MODES, Settings, load_settings
from app.email_service import (
    send_password_reset_email,
    send_payment_receipt_email,
    send_verification_email,
)
from app.generators import build_docx_bytes, build_html_bytes, build_invoice_pdf_bytes, build_pdf_bytes
from app.memory import create_sqlite_backup, export_json_backup
from app.models import DEFAULT_MODEL_ID, SURYA_MODELS, plan_allows_model
from app.ratelimit import SlidingWindowLimiter

STATIC_DIR = Path(__file__).resolve().parent / "static"
SESSION_COOKIE_NAME = "surya_session"
CSRF_COOKIE_NAME = "surya_csrf"
CSRF_EXEMPT_PATHS = {
    "/api/auth/login",
    "/api/auth/signup",
    "/api/auth/forgot-password",
    "/api/auth/reset-password",
    "/api/auth/verify-email",
    "/api/auth/resend-verification",
    "/api/billing/webhook",
}
ALLOWED_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


class SignUpRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)
    password: str = Field(..., min_length=1, max_length=128)
    totp_code: str = Field(default="", max_length=16)


class EnableTotpRequest(BaseModel):
    code: str = Field(..., min_length=6, max_length=12)


class DisableTotpRequest(BaseModel):
    password: str = Field(default="", max_length=128)
    code: str = Field(default="", max_length=12)


class ForgotPasswordRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=10, max_length=200)
    new_password: str = Field(..., min_length=8, max_length=128)


class ImageInput(BaseModel):
    mime_type: str
    data: str


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, description="User message to send to Surya AI.")
    session_id: str | None = Field(default=None, description="Existing chat session ID.")
    topic: str | None = Field(default=None, description="Optional topic to lock replies onto.")
    model_id: str = Field(default=DEFAULT_MODEL_ID, description="Selected Surya AI model ID.")
    persona: str = Field(default="default", description="Optional response persona.")
    mode: str = Field(default="chat", description="Optional specialized mode (chat, image, deep_research, pdf, learning).")
    gem_id: str = Field(default="", description="Optional custom Surya Agent (Gem) ID.")
    language: str = Field(default="en", description="Preferred reply language code.")
    images: list[ImageInput] | None = Field(default=None, description="Optional base64 images.")
    rewind_last: bool = Field(default=False, description="Rewind last turn before sending.")


class PinSessionRequest(BaseModel):
    pinned: bool


class AssignProjectRequest(BaseModel):
    project_id: str = Field(default="", max_length=40)


class CreateProjectRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=60)
    description: str = Field(default="", max_length=200)


class CreateReminderRequest(BaseModel):
    title: str = Field(..., min_length=2, max_length=160)
    due_at: str = Field(default="", max_length=40)


class UpdateReminderRequest(BaseModel):
    done: bool


class CanvasExportRequest(BaseModel):
    title: str = Field(default="Surya AI Document", max_length=140)
    subtitle: str = Field(default="", max_length=200)
    filename: str = Field(default="surya_canvas", max_length=100)
    format: str = Field(default="pdf", max_length=10)
    content: str = Field(..., min_length=1, max_length=120_000)


class CanvasExportPdfRequest(BaseModel):
    title: str = Field(default="Surya AI Document", max_length=140)
    subtitle: str = Field(default="", max_length=200)
    filename: str = Field(default="surya_canvas.pdf", max_length=100)
    content: str = Field(..., min_length=1, max_length=120_000)


class CreateGemRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    description: str = Field(default="", max_length=300)
    instructions: str = Field(..., min_length=1, max_length=8000)
    default_mode: str = Field(default="chat", max_length=30)


class RenameSessionRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)


class MemoryRequest(BaseModel):
    fact: str = Field(..., min_length=2, max_length=300)


class CreateOrderRequest(BaseModel):
    plan_id: str = Field(..., description="Target Surya AI paid model/plan ID.")


class VerifyPaymentRequest(BaseModel):
    razorpay_order_id: str
    razorpay_payment_id: str
    razorpay_signature: str


class AdminPlanUpdateRequest(BaseModel):
    plan_id: str


class VerifyEmailRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)
    code: str = Field(..., min_length=6, max_length=12)


class ResendVerificationRequest(BaseModel):
    email: str = Field(..., min_length=5, max_length=120)


class FeedbackRequest(BaseModel):
    message_index: int = Field(..., ge=0)
    rating: int = Field(...)


class ReportReplyRequest(BaseModel):
    message_index: int = Field(default=0, ge=0)
    reason: str = Field(default="Inappropriate or harmful content", max_length=200)
    snippet: str = Field(default="", max_length=180)


class AdminRoleUpdateRequest(BaseModel):
    role: str


class ChatResponse(BaseModel):
    session_id: str
    topic: str
    model_id: str
    reply: str


def _extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    return cookie_token.strip() if cookie_token else None


def _validate_images(images: list[ImageInput] | None) -> list[dict[str, str]] | None:
    if not images:
        return None
    if len(images) > 3:
        raise HTTPException(status_code=400, detail="Maximum 3 images per message.")
    validated = []
    for img in images:
        if img.mime_type not in ALLOWED_IMAGE_MIMES:
            raise HTTPException(status_code=400, detail=f"Unsupported image type: {img.mime_type}")
        if len(img.data) > 6_000_000:
            raise HTTPException(status_code=400, detail="Image size exceeds 4 MB limit.")
        validated.append({"mime_type": img.mime_type, "data": img.data})
    return validated


def _render_policy_page(title: str, body_html: str) -> HTMLResponse:
    safe_title = html.escape(title)
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{safe_title} — {AI_NAME}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background:#0e1117; color:#e2e8f0; margin:0; padding:32px 16px; line-height:1.65; }}
    main {{ max-width:760px; margin:0 auto; background:#131720; border:1px solid #2a3346; border-radius:16px; padding:28px; }}
    h1 {{ margin-top:0; color:#93c5fd; }}
    h2 {{ color:#cbd5e1; margin-top:22px; font-size:1.05rem; }}
    a {{ color:#60a5fa; }}
    nav {{ margin-top:24px; padding-top:14px; border-top:1px solid #2a3346; display:flex; gap:14px; flex-wrap:wrap; font-size:0.88rem; }}
  </style>
</head>
<body>
  <main>
    <h1>{safe_title}</h1>
    {body_html}
    <nav>
      <a href="/">Back to {AI_NAME}</a>
      <a href="/policies/terms">Terms &amp; Conditions</a>
      <a href="/policies/privacy">Privacy Policy</a>
      <a href="/policies/refund">Refund &amp; Cancellation</a>
      <a href="/policies/contact">Contact Us</a>
    </nav>
  </main>
</body>
</html>"""
    return HTMLResponse(page)


def create_app(
    custom_agent: ProjectAgent | None = None,
    custom_settings: Settings | None = None,
    custom_user_store: UserStore | None = None,
    custom_billing_store: BillingStore | None = None,
) -> FastAPI:
    """Create the Surya AI FastAPI application with auth, admin, Razorpay, RAG, and streaming."""
    settings = custom_settings or load_settings()
    login_limiter = SlidingWindowLimiter(max_requests=15, window_seconds=60)
    signup_limiter = SlidingWindowLimiter(max_requests=10, window_seconds=60)
    auth_action_limiter = SlidingWindowLimiter(max_requests=10, window_seconds=60)
    upload_limiter = SlidingWindowLimiter(max_requests=20, window_seconds=60)
    chat_limiter = SlidingWindowLimiter(max_requests=40, window_seconds=60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        agent = custom_agent or ProjectAgent(settings)
        users = custom_user_store or UserStore(
            settings.db_path,
            admin_email=settings.admin_email,
            require_email_verification=settings.require_email_verification,
            database_url=settings.database_url,
        )
        billing = custom_billing_store or BillingStore(settings)
        app.state.agent = agent
        app.state.users = users
        app.state.billing = billing
        app.state.settings = settings
        try:
            yield
        finally:
            if custom_agent is None:
                agent.close()
            if custom_user_store is None:
                users.close()
            if custom_billing_store is None:
                billing.close()

    app = FastAPI(title=AI_NAME, version="5.0.0", lifespan=lifespan)

    @app.exception_handler(UpgradeRequiredError)
    async def upgrade_required_handler(_request: Request, exc: UpgradeRequiredError):
        return JSONResponse(
            status_code=status.HTTP_402_PAYMENT_REQUIRED,
            content={
                "detail": exc.message,
                "code": exc.code,
                "required_plan": exc.required_plan,
            },
        )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.allowed_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def add_security_headers(request: Request, call_next):
        # Double-submit cookie CSRF check for cookie-authenticated mutations
        if (
            request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and request.url.path not in CSRF_EXEMPT_PATHS
            and not request.headers.get("authorization", "").lower().startswith("bearer ")
            and SESSION_COOKIE_NAME in request.cookies
        ):
            csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
            csrf_header = request.headers.get("x-csrf-token", "")
            if csrf_cookie and (not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header)):
                return JSONResponse(
                    status_code=status.HTTP_403_FORBIDDEN,
                    content={"detail": "CSRF token missing or invalid. Please refresh the page."},
                )

        response = await call_next(request)
        if request.url.path == "/" and CSRF_COOKIE_NAME not in request.cookies:
            response.set_cookie(
                key=CSRF_COOKIE_NAME,
                value=secrets.token_urlsafe(24),
                httponly=False,
                samesite="lax",
                secure=app.state.settings.cookie_secure,
                max_age=86400 * 7,
                path="/",
            )
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "microphone=(self), camera=(self), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://*.razorpay.com; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://*.razorpay.com; "
            "font-src 'self' data: https://cdn.jsdelivr.net https://*.razorpay.com; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self' https://*.razorpay.com; "
            "frame-src 'self' https://*.razorpay.com; "
            "form-action 'self' https://*.razorpay.com; "
            "base-uri 'self'; frame-ancestors 'none';",
        )
        if app.state.settings.cookie_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    def get_current_user(request: Request) -> dict[str, str]:
        token = _extract_token(request)
        if not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required. Please log in.",
            )
        payload = verify_access_token(token, app.state.settings.auth_secret)
        if not payload or "sub" not in payload:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session expired or invalid. Please log in again.",
            )
        user = app.state.users.get_user_by_id(payload["sub"])
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User account not found. Please sign up or log in.",
            )
        if int(payload.get("tv", 0)) != int(user.get("token_version", 0)):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session revoked. Please log in again.",
            )
        return user

    def require_admin(current_user: dict[str, str] = Depends(get_current_user)) -> dict[str, str]:
        if current_user.get("role") != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Administrator privileges required.",
            )
        return current_user

    def _enforce_rate_limit(limiter: SlidingWindowLimiter, key: str) -> None:
        allowed, retry_after = limiter.allow(key)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded. Try again in {retry_after}s.",
                headers={"Retry-After": str(retry_after)},
            )

    def _prepare_chat_turn(
        payload: ChatRequest,
        user: dict[str, str],
    ) -> tuple[str, str, str, str, str, list[dict[str, str]] | None]:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing

        if custom_agent is None and not app.state.settings.google_api_key:
            raise HTTPException(status_code=500, detail="API key is not configured in .env.")

        _enforce_rate_limit(chat_limiter, f"chat:{user['user_id']}")
        images = _validate_images(payload.images)

        usage_summary = agent.usage.get_user_summary(user["user_id"])
        try:
            spec = billing.check_chat_access(
                user_id=user["user_id"],
                model_id=payload.model_id,
                requests_used=usage_summary["requests_today"],
                has_images=bool(images),
                is_admin=(user.get("role") == "admin"),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        session_id = (payload.session_id or "").strip() or uuid4().hex[:12]
        existing_any = agent.sessions.get_session(session_id)
        if existing_any is not None and existing_any["user_id"] != user["user_id"]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have access to this chat session.",
            )

        if payload.rewind_last and existing_any is not None:
            agent.rewind_last_turn(session_id)

        topic = (
            payload.topic.strip()
            if payload.topic is not None
            else (existing_any["topic"] if existing_any else "")
        )
        persona = payload.persona if payload.persona in PERSONAS else "default"
        mode = payload.mode if payload.mode in SURYA_MODES else "chat"
        return session_id, topic, spec.model_id, persona, mode, images

    @app.get("/", include_in_schema=False)
    def serve_ui() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/manifest.json", include_in_schema=False)
    def serve_manifest() -> FileResponse:
        return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js", include_in_schema=False)
    def serve_sw() -> FileResponse:
        return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")

    @app.get("/icon-192.png", include_in_schema=False)
    def serve_icon_192() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon-192.png", media_type="image/png")

    @app.get("/icon-512.png", include_in_schema=False)
    def serve_icon_512() -> FileResponse:
        return FileResponse(STATIC_DIR / "icon-512.png", media_type="image/png")

    @app.get("/apple-touch-icon.png", include_in_schema=False)
    def serve_apple_icon() -> FileResponse:
        return FileResponse(STATIC_DIR / "apple-touch-icon.png", media_type="image/png")

    @app.get("/screenshot-desktop.png", include_in_schema=False)
    def serve_shot_desktop() -> FileResponse:
        return FileResponse(STATIC_DIR / "screenshot-desktop.png", media_type="image/png")

    @app.get("/screenshot-mobile.png", include_in_schema=False)
    def serve_shot_mobile() -> FileResponse:
        return FileResponse(STATIC_DIR / "screenshot-mobile.png", media_type="image/png")

    @app.get("/robots.txt", include_in_schema=False)
    def robots_txt() -> PlainTextResponse:
        return PlainTextResponse("User-agent: *\nAllow: /\nAllow: /policies/\nDisallow: /api/\n")

    @app.get("/api/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "name": AI_NAME,
            "database_backend": "postgresql" if app.state.users.db.is_postgres else "sqlite",
            "api_key_configured": "yes" if app.state.settings.google_api_key else "no",
            "google_oauth_configured": (
                "yes"
                if (app.state.settings.google_client_id and app.state.settings.google_client_secret)
                else "no"
            ),
            "require_email_verification": (
                "yes" if app.state.settings.require_email_verification else "no"
            ),
        }

    # ================= RAZORPAY COMPLIANCE POLICY PAGES =================

    @app.get("/policies/terms", include_in_schema=False)
    def policy_terms() -> HTMLResponse:
        return _render_policy_page(
            "Terms & Conditions",
            "<p>By signing up for and using Surya AI, you agree to use the service lawfully and responsibly.</p>"
            "<h2>Subscriptions &amp; Pricing</h2>"
            "<p>Surya Mini is free. Surya Core (Rs.299 / 30 days) and Surya Ultra (Rs.799 / 30 days) are optional paid upgrades billed in INR via Razorpay.</p>"
            "<h2>Acceptable Use</h2>"
            "<p>Users must not abuse API rate limits, attempt unauthorized access, or upload unlawful content.</p>",
        )

    @app.get("/policies/privacy", include_in_schema=False)
    def policy_privacy() -> HTMLResponse:
        return _render_policy_page(
            "Privacy Policy",
            "<p>Surya AI collects only your name, email address, securely hashed password, chat sessions, uploaded documents, and payment order references required to provide the service.</p>"
            "<h2>Data Isolation</h2>"
            "<p>Your chats, notes, memories, and uploaded documents are isolated per user account. Payment card/UPI details are handled directly by Razorpay and never stored on Surya AI servers.</p>",
        )

    @app.get("/policies/refund", include_in_schema=False)
    def policy_refund() -> HTMLResponse:
        support = html.escape(app.state.settings.support_email)
        return _render_policy_page(
            "Refund & Cancellation Policy",
            "<p>Paid Surya AI plans (Surya Core and Surya Ultra) are 30-day non-auto-renewing passes.</p>"
            "<h2>Refunds</h2>"
            f"<p>If a payment was debited but your plan did not activate, or in case of duplicate charges, contact <strong>{support}</strong> with your Razorpay Order/Payment ID within 7 days for verification and refund processing (5-7 business days).</p>",
        )

    @app.get("/policies/contact", include_in_schema=False)
    def policy_contact() -> HTMLResponse:
        support = html.escape(app.state.settings.support_email)
        return _render_policy_page(
            "Contact Us",
            f"<p>For account support, billing questions, or Razorpay payment inquiries, reach out to:</p>"
            f"<p><strong>Support Email:</strong> {support}</p>"
            "<p><strong>Service:</strong> Surya AI Conversational Platform</p>",
        )

    # ================= AUTHENTICATION =================

    @app.post("/api/auth/signup", status_code=status.HTTP_201_CREATED)
    def signup(payload: SignUpRequest, request: Request) -> dict:
        client_host = request.client.host if request.client else "unknown"
        _enforce_rate_limit(signup_limiter, f"signup:{client_host}")
        users: UserStore = app.state.users
        if app.state.settings.require_email_verification:
            try:
                clean_email, code = users.stage_pending_signup(
                    name=payload.name,
                    email=payload.email,
                    password=payload.password,
                )
            except DuplicateEmailError as exc:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

            email_sent = send_verification_email(app.state.settings, clean_email, code)
            return {
                "message": (
                    "Verification code sent! Enter the 6-digit code from your Gmail to complete registration."
                    if email_sent
                    else "Could not send verification email yet. Your account is NOT registered yet — check SMTP settings and click Resend."
                ),
                "requires_verification": True,
                "email_sent": email_sent,
                "pending_email": clean_email,
            }

        try:
            user = users.create_user(name=payload.name, email=payload.email, password=payload.password)
        except DuplicateEmailError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

        return {
            "message": "Account created successfully. Please log in to continue.",
            "requires_verification": False,
            "user": user,
        }

    @app.post("/api/auth/verify-email")
    def verify_email(payload: VerifyEmailRequest) -> dict[str, str]:
        if not app.state.users.verify_email_code(payload.email, payload.code):
            raise HTTPException(status_code=400, detail="Verification code is invalid or expired.")
        return {"message": "Email verified! You can now log in."}

    @app.post("/api/auth/resend-verification")
    def resend_verification(payload: ResendVerificationRequest) -> dict[str, str]:
        code = app.state.users.create_email_verification(payload.email)
        if code:
            send_verification_email(app.state.settings, payload.email.strip().lower(), code)
        return {"message": "If an account exists for that email, a new verification code was sent."}

    @app.post("/api/auth/login")
    def login(payload: LoginRequest, request: Request, response: Response) -> dict:
        client_host = request.client.host if request.client else "unknown"
        _enforce_rate_limit(login_limiter, f"login:{client_host}")

        users: UserStore = app.state.users
        try:
            user = users.authenticate(
                email=payload.email,
                password=payload.password,
                totp_code=payload.totp_code,
            )
        except AccountLockedError as exc:
            raise HTTPException(status_code=status.HTTP_423_LOCKED, detail=str(exc)) from exc
        except TotpRequiredError as exc:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"detail": str(exc), "code": "TOTP_REQUIRED"},
            )
        except EmailNotVerifiedError as exc:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password.")

        token = create_access_token(
            user_id=user["user_id"],
            email=user["email"],
            secret=app.state.settings.auth_secret,
            token_version=int(user.get("token_version") or 0),
        )
        csrf_token = secrets.token_urlsafe(24)
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=token,
            httponly=True,
            samesite="lax",
            secure=app.state.settings.cookie_secure,
            max_age=86400 * 7,
            path="/",
        )
        response.set_cookie(
            key=CSRF_COOKIE_NAME,
            value=csrf_token,
            httponly=False,
            samesite="lax",
            secure=app.state.settings.cookie_secure,
            max_age=86400 * 7,
            path="/",
        )
        return {"user": user, "access_token": token, "csrf_token": csrf_token}

    @app.get("/api/auth/google/login")
    def google_login() -> RedirectResponse:
        s = app.state.settings
        if not s.google_client_id or not s.google_client_secret:
            raise HTTPException(
                status_code=503,
                detail="Google OAuth is not configured. Set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in .env.",
            )
        state = secrets.token_urlsafe(24)
        params = urlencode(
            {
                "client_id": s.google_client_id,
                "redirect_uri": s.google_redirect_uri,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "access_type": "online",
                "prompt": "select_account",
            }
        )
        resp = RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{params}", status_code=302)
        resp.set_cookie(
            key="surya_oauth_state",
            value=state,
            httponly=True,
            samesite="lax",
            secure=s.cookie_secure,
            max_age=600,
            path="/",
        )
        return resp

    @app.get("/api/auth/google/callback")
    def google_callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
        s = app.state.settings
        if not s.google_client_id or not s.google_client_secret:
            raise HTTPException(status_code=503, detail="Google OAuth is not configured.")
        expected_state = request.cookies.get("surya_oauth_state", "")
        if not code or not state or not expected_state or state != expected_state:
            raise HTTPException(status_code=400, detail="Invalid OAuth state or authorization code.")

        with httpx.Client(timeout=15.0) as client:
            token_resp = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": s.google_client_id,
                    "client_secret": s.google_client_secret,
                    "redirect_uri": s.google_redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
            token_resp.raise_for_status()
            access_token = token_resp.json().get("access_token", "")
            user_resp = client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            user_resp.raise_for_status()
            profile = user_resp.json()

        email = profile.get("email", "")
        if not email:
            raise HTTPException(status_code=400, detail="Google account did not provide an email address.")

        user = app.state.users.upsert_oauth_user(name=profile.get("name", ""), email=email)
        jwt_token = create_access_token(
            user_id=user["user_id"],
            email=user["email"],
            secret=s.auth_secret,
        )
        resp = RedirectResponse("/", status_code=302)
        resp.delete_cookie("surya_oauth_state", path="/")
        resp.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=jwt_token,
            httponly=True,
            samesite="lax",
            secure=s.cookie_secure,
            max_age=86400 * 7,
            path="/",
        )
        return resp

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict[str, str]:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")
        return {"status": "logged_out"}

    @app.post("/api/auth/logout-all")
    def logout_all_devices(
        response: Response,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        app.state.users.revoke_all_sessions(current_user["user_id"])
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")
        return {"status": "all_sessions_revoked"}

    @app.get("/api/auth/2fa/status")
    def get_2fa_status(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        return {"totp_enabled": bool(current_user.get("totp_enabled"))}

    @app.post("/api/auth/2fa/setup")
    def setup_2fa(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        try:
            return app.state.users.begin_totp_setup(current_user["user_id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/2fa/enable")
    def enable_2fa(
        payload: EnableTotpRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        try:
            ok = app.state.users.enable_totp(current_user["user_id"], payload.code)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=400, detail="Invalid 6-digit authenticator code.")
        return {"totp_enabled": True, "message": "Two-factor authentication enabled!"}

    @app.post("/api/auth/2fa/disable")
    def disable_2fa(
        payload: DisableTotpRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        if not app.state.users.disable_totp(
            current_user["user_id"],
            password=payload.password,
            code=payload.code,
        ):
            raise HTTPException(
                status_code=400,
                detail="Enter your valid account password or current 6-digit 2FA code to disable.",
            )
        return {"totp_enabled": False, "message": "Two-factor authentication disabled."}

    @app.delete("/api/auth/account")
    def delete_my_account(
        response: Response,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        uid = current_user["user_id"]
        agent: ProjectAgent = app.state.agent
        # Clean LangGraph checkpoints for all user sessions first
        for s in agent.sessions.list_sessions(user_id=uid):
            agent.sessions.delete_session(s["session_id"], user_id=uid)
        app.state.users.delete_user_account(uid)
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"status": "deleted"}

    @app.get("/api/auth/export-data")
    def export_my_data(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        uid = current_user["user_id"]
        agent: ProjectAgent = app.state.agent
        return {
            "user": current_user,
            "sessions": agent.sessions.list_sessions(user_id=uid),
            "memories": agent.memories.list_memories(uid),
            "documents": agent.documents.list_documents(uid),
            "files": agent.files.list_files(uid),
            "gems": agent.gems.list_gems(uid),
            "shares": agent.shares.list_shares(uid),
            "usage": agent.usage.get_user_summary(uid),
        }

    @app.post("/api/auth/forgot-password")
    def forgot_password(payload: ForgotPasswordRequest, request: Request) -> dict[str, str]:
        client_host = request.client.host if request.client else "unknown"
        _enforce_rate_limit(auth_action_limiter, f"forgot:{client_host}")
        token = app.state.users.create_password_reset(payload.email)
        if token:
            send_password_reset_email(app.state.settings, payload.email.strip().lower(), token)
        return {
            "message": "If an account exists for that email, password reset instructions have been sent."
        }

    @app.post("/api/auth/reset-password")
    def reset_password(payload: ResetPasswordRequest) -> dict[str, str]:
        try:
            ok = app.state.users.reset_password(payload.token, payload.new_password)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not ok:
            raise HTTPException(status_code=400, detail="Reset token is invalid or expired.")
        return {"message": "Password reset successfully. Please log in."}

    @app.get("/api/auth/me")
    def me(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        return {"user": current_user}

    # ================= MODELS, SUBSCRIPTIONS & RAZORPAY BILLING =================

    @app.get("/api/billing/plans")
    def billing_plans(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        billing: BillingStore = app.state.billing
        agent: ProjectAgent = app.state.agent
        sub = billing.get_subscription(
            current_user["user_id"], is_admin=(current_user.get("role") == "admin")
        )
        usage = agent.usage.get_user_summary(current_user["user_id"])

        models_out = []
        for spec in SURYA_MODELS.values():
            msg_limit = (
                app.state.settings.free_message_limit
                if spec.tier == "free"
                else spec.monthly_message_limit
            )
            models_out.append(
                {
                    "model_id": spec.model_id,
                    "display_name": spec.display_name,
                    "tier": spec.tier,
                    "tagline": spec.tagline,
                    "price_inr": spec.price_inr,
                    "duration_days": spec.duration_days,
                    "message_limit": msg_limit,
                    "daily_image_limit": (
                        app.state.settings.daily_image_limit
                        if spec.tier == "free"
                        else spec.daily_image_limit
                    ),
                    "allow_vision": spec.allow_vision,
                    "unlocked": plan_allows_model(sub["tier"], spec),
                }
            )

        return {
            "models": models_out,
            "personas": [{"id": k, "label": v[0]} for k, v in PERSONAS.items()],
            "subscription": sub,
            "usage": usage,
            "razorpay_configured": billing.razorpay_configured(),
            "orders": billing.list_orders(current_user["user_id"]),
        }

    @app.post("/api/billing/create-order")
    def create_order(
        payload: CreateOrderRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        billing: BillingStore = app.state.billing
        try:
            return billing.create_order(
                user_id=current_user["user_id"],
                user_email=current_user["email"],
                user_name=current_user["name"],
                plan_id=payload.plan_id,
            )
        except RazorpayNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Razorpay order creation failed: {exc}") from exc

    @app.post("/api/billing/verify-payment")
    def verify_payment(
        payload: VerifyPaymentRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        billing: BillingStore = app.state.billing
        try:
            sub = billing.verify_razorpay_payment(
                user_id=current_user["user_id"],
                order_id=payload.razorpay_order_id,
                payment_id=payload.razorpay_payment_id,
                signature=payload.razorpay_signature,
            )
        except RazorpayNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        plan_spec = SURYA_MODELS.get(sub["plan_id"], SURYA_MODELS["surya-core"])
        inv_no = f"INV-SURYA-{payload.razorpay_order_id[-8:].upper()}"
        inv_pdf = build_invoice_pdf_bytes(
            invoice_no=inv_no,
            customer_name=current_user["name"],
            customer_email=current_user["email"],
            customer_id=current_user["user_id"],
            plan_name=plan_spec.display_name,
            plan_tier=plan_spec.tier,
            duration_days=plan_spec.duration_days or 30,
            message_limit=plan_spec.monthly_message_limit,
            daily_image_limit=plan_spec.daily_image_limit,
            amount_inr=plan_spec.price_inr,
            currency="INR",
            order_id=payload.razorpay_order_id,
            payment_id=payload.razorpay_payment_id,
            status="paid",
            paid_at=datetime.now(timezone.utc).isoformat(),
            expires_at=sub.get("expires_at", ""),
            support_email=app.state.settings.support_email,
        )
        send_payment_receipt_email(
            app.state.settings,
            to_email=current_user["email"],
            plan_name=sub["display_name"],
            order_id=payload.razorpay_order_id,
            payment_id=payload.razorpay_payment_id,
            amount_inr=plan_spec.price_inr,
            invoice_pdf_bytes=inv_pdf,
            invoice_no=inv_no,
        )
        return {
            "status": "upgraded",
            "subscription": sub,
            "invoice_no": inv_no,
            "invoice_url": f"/api/billing/orders/{payload.razorpay_order_id}/invoice",
        }

    @app.get("/api/billing/orders")
    def list_my_orders(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        billing: BillingStore = app.state.billing
        rows = billing.list_orders(current_user["user_id"])
        out = []
        for r in rows:
            spec = SURYA_MODELS.get(r["plan_id"], SURYA_MODELS["surya-core"])
            inv_no = f"INV-SURYA-{str(r['order_id'])[-8:].upper()}"
            out.append(
                {
                    **r,
                    "plan_name": spec.display_name,
                    "amount_inr": int(r.get("amount_paise") or 0) // 100,
                    "invoice_no": inv_no,
                    "invoice_url": f"/api/billing/orders/{r['order_id']}/invoice",
                }
            )
        return {"orders": out}

    @app.get("/api/billing/orders/{order_id}/invoice")
    def download_invoice_pdf(
        order_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> Response:
        billing: BillingStore = app.state.billing
        order = billing.get_order_by_id(order_id)
        if not order:
            raise HTTPException(status_code=404, detail="Invoice order not found.")
        if order["user_id"] != current_user["user_id"] and current_user.get("role") != "admin":
            raise HTTPException(status_code=403, detail="You do not have access to this invoice.")
        if order.get("status") != "paid":
            raise HTTPException(status_code=400, detail="Invoice is available only for paid orders.")

        owner = app.state.users.get_user_by_id(order["user_id"]) or current_user
        sub = billing.get_subscription(order["user_id"])
        spec = SURYA_MODELS.get(order["plan_id"], SURYA_MODELS["surya-core"])
        inv_no = f"INV-SURYA-{order_id[-8:].upper()}"
        amount_inr = int(order.get("amount_paise") or 0) / 100.0
        pdf_bytes = build_invoice_pdf_bytes(
            invoice_no=inv_no,
            customer_name=owner.get("name", "Surya AI User"),
            customer_email=owner.get("email", ""),
            customer_id=order["user_id"],
            plan_name=spec.display_name,
            plan_tier=spec.tier,
            duration_days=spec.duration_days or 30,
            message_limit=spec.monthly_message_limit,
            daily_image_limit=spec.daily_image_limit,
            amount_inr=amount_inr if amount_inr > 0 else spec.price_inr,
            currency=str(order.get("currency") or "INR"),
            order_id=order["order_id"],
            payment_id=str(order.get("payment_id") or ""),
            status=str(order.get("status") or "paid"),
            paid_at=str(order.get("paid_at") or order.get("created_at") or ""),
            expires_at=sub.get("expires_at", "") if sub.get("plan_id") == order["plan_id"] else "",
            support_email=app.state.settings.support_email,
            payment_mode=str(order.get("mode") or "Razorpay").title(),
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="SuryaAI-Invoice-{inv_no}.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @app.post("/api/billing/orders/{order_id}/sync")
    def sync_order(
        order_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        billing: BillingStore = app.state.billing
        try:
            return billing.sync_order_status(user_id=current_user["user_id"], order_id=order_id)
        except RazorpayNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/billing/webhook")
    async def razorpay_webhook(request: Request) -> dict[str, str]:
        billing: BillingStore = app.state.billing
        raw_body = await request.body()
        sig = request.headers.get("X-Razorpay-Signature", "")
        try:
            return billing.handle_webhook(raw_body=raw_body, signature=sig)
        except RazorpayNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ================= ADMIN DASHBOARD =================

    @app.get("/api/admin/overview")
    def admin_overview(_admin: dict[str, str] = Depends(require_admin)) -> dict:
        users: UserStore = app.state.users
        billing: BillingStore = app.state.billing
        agent: ProjectAgent = app.state.agent

        user_rows = []
        for u in users.list_users():
            sub = billing.get_subscription(u["user_id"])
            usage = agent.usage.get_user_summary(u["user_id"])
            user_rows.append(
                {
                    **u,
                    "plan_id": sub["plan_id"],
                    "tier": sub["tier"],
                    "requests": usage["requests"],
                    "total_tokens": usage["total_tokens"],
                }
            )
        return {
            "summary": {
                "total_users": len(user_rows),
                **billing.admin_summary(),
                **agent.feedback.admin_summary(),
            },
            "users": user_rows,
        }

    @app.get("/api/admin/analytics")
    def admin_analytics(_admin: dict[str, str] = Depends(require_admin)) -> dict:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        today = datetime.now(timezone.utc).date()
        days = [(today - timedelta(days=i)).isoformat() for i in range(13, -1, -1)]
        msg_counts = agent.usage.get_daily_counts()
        img_counts = agent.files.get_daily_counts()
        rev_counts = billing.get_daily_revenue_inr()
        series = [
            {
                "date": d,
                "label": d[5:],
                "messages": msg_counts.get(d, 0),
                "images": img_counts.get(d, 0),
                "revenue_inr": rev_counts.get(d, 0.0),
            }
            for d in days
        ]
        return {
            "days": series,
            "modes": agent.usage.get_mode_breakdown(),
            "totals": {
                "messages_14d": sum(x["messages"] for x in series),
                "images_14d": sum(x["images"] for x in series),
                "revenue_14d": round(sum(x["revenue_inr"] for x in series), 2),
            },
        }

    @app.post("/api/admin/orders/{order_id}/sync")
    def admin_sync_order(
        order_id: str,
        _admin: dict[str, str] = Depends(require_admin),
    ) -> dict:
        billing: BillingStore = app.state.billing
        row = billing.get_order_by_id(order_id)
        if not row:
            raise HTTPException(status_code=404, detail="Order not found.")
        try:
            return billing.sync_order_status(user_id=row["user_id"], order_id=order_id)
        except RazorpayNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.post("/api/admin/users/{user_id}/plan")
    def admin_update_plan(
        user_id: str,
        payload: AdminPlanUpdateRequest,
        _admin: dict[str, str] = Depends(require_admin),
    ) -> dict:
        if not app.state.users.get_user_by_id(user_id):
            raise HTTPException(status_code=404, detail="User not found.")
        try:
            sub = app.state.billing.activate_plan(user_id, payload.plan_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        app.state.users.log_admin_action(
            _admin["user_id"], "plan_grant", target_id=user_id, detail=f"plan={payload.plan_id}"
        )
        return {"user_id": user_id, "subscription": sub}

    @app.post("/api/admin/users/{user_id}/role")
    def admin_update_role(
        user_id: str,
        payload: AdminRoleUpdateRequest,
        _admin: dict[str, str] = Depends(require_admin),
    ) -> dict[str, str]:
        try:
            updated = app.state.users.set_role(user_id, payload.role)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not updated:
            raise HTTPException(status_code=404, detail="User not found.")
        clean_role = payload.role.strip().lower()
        if clean_role == "user":
            # Reset manual/admin Ultra access back to Free if they have no paid Razorpay order
            billing: BillingStore = app.state.billing
            has_paid = any(o.get("status") == "paid" for o in billing.list_orders(user_id))
            if not has_paid:
                billing.db.execute("DELETE FROM user_subscriptions WHERE user_id = ?", (user_id,), commit=True)
        app.state.users.log_admin_action(
            _admin["user_id"], "role_change", target_id=user_id, detail=f"role={clean_role}"
        )
        return {"user_id": user_id, "role": clean_role}

    @app.get("/api/admin/audit")
    def admin_audit_logs(
        limit: int = Query(default=50, ge=1, le=200),
        _admin: dict[str, str] = Depends(require_admin),
    ) -> dict:
        return {"logs": app.state.users.list_admin_audit_logs(limit=limit)}

    def _make_backup_file() -> Path:
        backups_dir = app.state.settings.db_path.parent / "backups"
        if app.state.users.db.is_postgres:
            return export_json_backup(app.state.users.db, backups_dir)
        return create_sqlite_backup(app.state.settings.db_path, backups_dir)

    @app.post("/api/admin/backup")
    def admin_create_backup(_admin: dict[str, str] = Depends(require_admin)) -> dict:
        path = _make_backup_file()
        return {"filename": path.name, "size_bytes": path.stat().st_size}

    @app.get("/api/admin/backup")
    def admin_download_backup(_admin: dict[str, str] = Depends(require_admin)) -> FileResponse:
        path = _make_backup_file()
        return FileResponse(
            path,
            media_type="application/octet-stream",
            filename=path.name,
        )

    # ================= SESSIONS & EXPORT =================

    @app.get("/api/sessions")
    def list_sessions(
        q: str = Query(default="", max_length=80),
        project_id: str = Query(default="", max_length=40),
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, list[dict]]:
        agent: ProjectAgent = app.state.agent
        return {
            "sessions": agent.sessions.list_sessions(
                user_id=current_user["user_id"], query=q, project_id=project_id
            )
        }

    @app.get("/api/sessions/{session_id}")
    def get_session(
        session_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        return {
            "session_id": session_id,
            "title": meta["title"],
            "topic": meta["topic"],
            "messages": agent.get_history(session_id),
            "feedback": agent.feedback.get_session_feedback(session_id, current_user["user_id"]),
        }

    @app.post("/api/sessions/{session_id}/feedback")
    def submit_feedback(
        session_id: str,
        payload: FeedbackRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        try:
            agent.feedback.set_feedback(
                session_id=session_id,
                user_id=current_user["user_id"],
                message_index=payload.message_index,
                rating=payload.rating,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "saved", "message_index": payload.message_index, "rating": payload.rating}

    @app.post("/api/sessions/{session_id}/report")
    def report_ai_reply(
        session_id: str,
        payload: ReportReplyRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        reason = payload.reason.strip() or "Inappropriate or harmful content"
        snippet = payload.snippet.strip().replace("\n", " ")[:120]
        app.state.users.log_admin_action(
            admin_user_id=current_user["user_id"],
            action="content_report",
            target_id=f"{session_id}:{payload.message_index}",
            detail=f"{reason} | {snippet}",
        )
        return {
            "status": "reported",
            "message": "Thank you — this reply has been reported for safety review.",
        }

    @app.get("/api/shares")
    def list_my_shares(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        rows = agent.shares.list_shares(current_user["user_id"])
        return {
            "shares": [
                {**r, "share_url": f"/share/{r['share_id']}"}
                for r in rows
            ]
        }

    @app.get("/api/apps/status")
    def get_apps_status(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        s = app.state.settings
        agent: ProjectAgent = app.state.agent
        uid = current_user["user_id"]
        has_cf = bool(s.cf_account_id and s.cf_api_token)
        has_google = bool(s.google_api_key)
        return {
            "apps": [
                {
                    "id": "chat",
                    "name": "Surya AI Chat Engine",
                    "description": f"Primary model: {s.gemini_model} with automatic fallback.",
                    "active": has_google,
                    "status": "Active" if has_google else "API key missing",
                },
                {
                    "id": "docs",
                    "name": "Knowledge Docs (RAG)",
                    "description": "Scan & search uploaded PDF, DOCX, XLSX, TXT, MD, CSV, JSON, PY files.",
                    "active": True,
                    "status": f"{len(agent.documents.list_documents(uid))} doc(s)",
                },
                {
                    "id": "pdf",
                    "name": "PDF Generator",
                    "description": "Generate styled updated PDFs with tables, headings, and embedded images.",
                    "active": True,
                    "status": "Active",
                },
                {
                    "id": "image_gen",
                    "name": "Image Generation & Photo Edit",
                    "description": (
                        f"Cloudflare Workers AI ({s.cf_image_model} / {s.cf_image_edit_model})"
                        if has_cf
                        else "Google Gemini Image (requires billed GOOGLE_API_KEY)"
                    ),
                    "active": has_cf or has_google,
                    "status": "Free tier active" if has_cf else ("Configured" if has_google else "Not configured"),
                },
                {
                    "id": "web",
                    "name": "Web Search & Reader",
                    "description": "Live DuckDuckGo search and safe public webpage extraction.",
                    "active": True,
                    "status": "Active",
                },
                {
                    "id": "python",
                    "name": "Python & Calculator",
                    "description": "Run isolated Python snippets and safe arithmetic.",
                    "active": True,
                    "status": "Active",
                },
                {
                    "id": "memory",
                    "name": "Saved Info & Notes",
                    "description": "Remember preferences across chats and manage private notes.",
                    "active": True,
                    "status": f"{len(agent.memories.list_memories(uid))} saved",
                },
            ]
        }

    @app.post("/api/sessions/{session_id}/share")
    def share_session(
        session_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        share = agent.shares.create_or_get_share(
            session_id=session_id,
            user_id=current_user["user_id"],
            title=meta["title"],
            topic=meta["topic"],
        )
        return {"share_id": share["share_id"], "share_url": f"/share/{share['share_id']}"}

    @app.delete("/api/sessions/{session_id}/share")
    def unshare_session(
        session_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        agent.shares.delete_share(session_id, current_user["user_id"])
        return {"status": "unshared"}

    @app.get("/share/{share_id}", include_in_schema=False)
    def view_shared_chat(share_id: str) -> HTMLResponse:
        agent: ProjectAgent = app.state.agent
        share = agent.shares.get_share(share_id)
        if not share:
            raise HTTPException(status_code=404, detail="Shared chat not found.")
        messages = agent.get_history(share["session_id"])
        blocks = []
        for m in messages:
            who = "User" if m["role"] == "user" else AI_NAME
            cls = "user" if m["role"] == "user" else "ai"
            blocks.append(
                f'<div class="msg {cls}"><strong>{html.escape(who)}</strong><div>{html.escape(m["content"])}</div></div>'
            )
        topic_html = (
            f'<p class="topic">Topic: {html.escape(share["topic"])}</p>' if share["topic"] else ""
        )
        page = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(share["title"])} — {AI_NAME}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background:#0e1117; color:#e2e8f0; margin:0; padding:28px 16px; }}
    main {{ max-width:800px; margin:0 auto; }}
    h1 {{ margin:0 0 6px; color:#93c5fd; }}
    .topic {{ color:#94a3b8; margin:0 0 20px; font-size:0.9rem; }}
    .msg {{ background:#131720; border:1px solid #2a3346; border-radius:12px; padding:14px 16px; margin-bottom:12px; white-space:pre-wrap; line-height:1.55; }}
    .msg.user {{ background:#242c3d; }}
    .msg strong {{ display:block; font-size:0.78rem; color:#60a5fa; margin-bottom:6px; text-transform:uppercase; }}
    a {{ color:#60a5fa; }}
  </style>
</head>
<body>
  <main>
    <h1>{html.escape(share["title"])}</h1>
    {topic_html}
    {''.join(blocks)}
    <p style="margin-top:20px;font-size:0.86rem;"><a href="/">Open {AI_NAME}</a></p>
  </main>
</body>
</html>"""
        return HTMLResponse(page)

    @app.patch("/api/sessions/{session_id}/pin")
    def pin_session(
        session_id: str,
        payload: PinSessionRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        if not agent.sessions.set_pinned(session_id, current_user["user_id"], payload.pinned):
            raise HTTPException(status_code=404, detail="Session not found.")
        return {"session_id": session_id, "is_pinned": 1 if payload.pinned else 0}

    @app.patch("/api/sessions/{session_id}/project")
    def assign_session_project(
        session_id: str,
        payload: AssignProjectRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        if not agent.sessions.set_project(session_id, current_user["user_id"], payload.project_id):
            raise HTTPException(status_code=404, detail="Session not found.")
        return {"session_id": session_id, "project_id": payload.project_id.strip()}

    @app.patch("/api/sessions/{session_id}")
    def rename_session(
        session_id: str,
        payload: RenameSessionRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.sessions.rename_session(session_id, current_user["user_id"], payload.title):
            raise HTTPException(status_code=404, detail="Session not found.")
        return {"session_id": session_id, "title": payload.title.strip()[:80]}

    @app.get("/api/sessions/{session_id}/export")
    def export_session(
        session_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> PlainTextResponse:
        agent: ProjectAgent = app.state.agent
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        messages = agent.get_history(session_id)
        lines = [f"# {meta['title']}"]
        if meta["topic"]:
            lines.append(f"**Topic:** {meta['topic']}")
        lines.append("")
        for msg in messages:
            speaker = "You" if msg["role"] == "user" else AI_NAME
            lines.append(f"## {speaker}\n\n{msg['content']}\n")
        return PlainTextResponse(
            "\n".join(lines),
            headers={"Content-Disposition": f'attachment; filename="surya-chat-{session_id}.md"'},
        )

    @app.delete("/api/sessions/{session_id}")
    def delete_session(
        session_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.sessions.delete_session(session_id, user_id=current_user["user_id"]):
            raise HTTPException(status_code=404, detail="Session not found.")
        return {"deleted": session_id}

    @app.post("/api/sessions/{session_id}/regenerate", response_model=ChatResponse)
    def regenerate_last(
        session_id: str,
        model_id: str = Query(default=DEFAULT_MODEL_ID),
        persona: str = Query(default="default"),
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> ChatResponse:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        meta = agent.sessions.get_session(session_id, user_id=current_user["user_id"])
        if meta is None:
            raise HTTPException(status_code=404, detail="Session not found.")
        usage_summary = agent.usage.get_user_summary(current_user["user_id"])
        spec = billing.check_chat_access(
            user_id=current_user["user_id"],
            model_id=model_id,
            requests_used=usage_summary["requests_today"],
            is_admin=(current_user.get("role") == "admin"),
        )
        last_prompt = agent.rewind_last_turn(session_id)
        if not last_prompt:
            raise HTTPException(status_code=400, detail="No previous message to regenerate.")
        reply = agent.chat(
            session_id=session_id,
            message=last_prompt,
            topic=meta["topic"],
            user_id=current_user["user_id"],
            model_id=spec.model_id,
            persona=persona if persona in PERSONAS else "default",
        )
        return ChatResponse(session_id=session_id, topic=meta["topic"], model_id=spec.model_id, reply=reply)

    # ================= CHAT & STREAMING =================

    @app.post("/api/chat", response_model=ChatResponse)
    def chat(
        payload: ChatRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> ChatResponse:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        session_id, topic, model_id, persona, mode, images = _prepare_chat_turn(payload, current_user)
        sub = billing.get_subscription(
            current_user["user_id"], is_admin=(current_user.get("role") == "admin")
        )
        lang = payload.language if payload.language in SURYA_LANGUAGES else "en"
        reply = agent.chat(
            session_id=session_id,
            message=payload.message.strip(),
            topic=topic,
            user_id=current_user["user_id"],
            images=images,
            model_id=model_id,
            persona=persona,
            mode=mode,
            gem_id=payload.gem_id.strip(),
            daily_image_limit=sub.get("daily_image_limit"),
            language=lang,
        )
        return ChatResponse(session_id=session_id, topic=topic, model_id=model_id, reply=reply)

    @app.post("/api/chat/stream")
    def chat_stream(
        payload: ChatRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> StreamingResponse:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        session_id, topic, model_id, persona, mode, images = _prepare_chat_turn(payload, current_user)
        sub = billing.get_subscription(
            current_user["user_id"], is_admin=(current_user.get("role") == "admin")
        )
        lang = payload.language if payload.language in SURYA_LANGUAGES else "en"

        def event_stream():
            events_q: queue.Queue[tuple[str, dict | str | None]] = queue.Queue()
            sentinel = object()

            def _produce() -> None:
                try:
                    for event in agent.stream_chat(
                        session_id=session_id,
                        message=payload.message.strip(),
                        topic=topic,
                        user_id=current_user["user_id"],
                        images=images,
                        model_id=model_id,
                        persona=persona,
                        mode=mode,
                        gem_id=payload.gem_id.strip(),
                        daily_image_limit=sub.get("daily_image_limit"),
                        language=lang,
                    ):
                        events_q.put(("event", event))
                except Exception as exc:
                    events_q.put(("error", str(exc)))
                finally:
                    events_q.put(("end", None))

            yield f"data: {json.dumps({'type': 'status', 'text': 'Processing your request...'})}\n\n"
            worker = threading.Thread(target=_produce, daemon=True)
            worker.start()
            while True:
                try:
                    kind, data = events_q.get(timeout=8.0)
                except queue.Empty:
                    yield f"data: {json.dumps({'type': 'heartbeat', 'text': 'Still processing...'})}\n\n"
                    continue
                if kind == "event":
                    yield f"data: {json.dumps(data)}\n\n"
                elif kind == "error":
                    yield f"data: {json.dumps({'type': 'error', 'detail': data})}\n\n"
                elif kind == "end":
                    _ = sentinel
                    break

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    # ================= DOCUMENTS (RAG) =================

    @app.get("/api/documents")
    def list_documents(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        return {"documents": agent.documents.list_documents(current_user["user_id"])}

    @app.post("/api/documents", status_code=status.HTTP_201_CREATED)
    async def upload_document(
        file: UploadFile = File(...),
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        _enforce_rate_limit(upload_limiter, f"upload:{current_user['user_id']}")
        agent: ProjectAgent = app.state.agent
        raw = await file.read()
        try:
            doc = agent.documents.add_document(
                user_id=current_user["user_id"],
                filename=file.filename or "upload.txt",
                raw_bytes=raw,
                api_key=app.state.settings.google_api_key,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Could not scan and index document: {exc}",
            ) from exc
        return {"document": doc}

    @app.delete("/api/documents/{doc_id}")
    def delete_document(
        doc_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.documents.delete_document(current_user["user_id"], doc_id):
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"deleted": doc_id}

    # ================= GENERATED FILES (PDFs & IMAGES) =================

    @app.get("/api/files")
    def list_generated_files(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        uid = current_user["user_id"]
        sub = billing.get_subscription(uid, is_admin=(current_user.get("role") == "admin"))
        return {
            "files": agent.files.list_files(uid),
            "image_quota": agent.files.get_daily_image_quota(
                uid, daily_limit=sub.get("daily_image_limit", app.state.settings.daily_image_limit)
            ),
        }

    @app.post("/api/canvas/export-pdf", status_code=status.HTTP_201_CREATED)
    def export_canvas_pdf(
        payload: CanvasExportPdfRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        _enforce_rate_limit(upload_limiter, f"canvas:{current_user['user_id']}")
        agent: ProjectAgent = app.state.agent
        pdf_bytes = build_pdf_bytes(
            title=payload.title.strip() or "Surya AI Document",
            markdown_content=payload.content,
            subtitle=payload.subtitle.strip(),
        )
        fname = payload.filename.strip() or "surya_canvas.pdf"
        if not fname.lower().endswith(".pdf"):
            fname += ".pdf"
        saved = agent.files.save_file(
            user_id=current_user["user_id"],
            filename=fname,
            mime_type="application/pdf",
            content=pdf_bytes,
        )
        return {"file": saved}

    @app.post("/api/canvas/export", status_code=status.HTTP_201_CREATED)
    def export_canvas_multi(
        payload: CanvasExportRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        _enforce_rate_limit(upload_limiter, f"canvas:{current_user['user_id']}")
        agent: ProjectAgent = app.state.agent
        fmt = (payload.format or "pdf").strip().lower()
        title = payload.title.strip() or "Surya AI Document"
        stem = Path(payload.filename.strip() or "surya_canvas").stem or "surya_canvas"
        if fmt == "docx":
            raw = build_docx_bytes(title=title, markdown_content=payload.content, subtitle=payload.subtitle.strip())
            saved = agent.files.save_file(
                user_id=current_user["user_id"],
                filename=f"{stem}.docx",
                mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                content=raw,
            )
        elif fmt == "html":
            raw = build_html_bytes(title=title, markdown_content=payload.content, subtitle=payload.subtitle.strip())
            saved = agent.files.save_file(
                user_id=current_user["user_id"],
                filename=f"{stem}.html",
                mime_type="text/html",
                content=raw,
            )
        else:
            raw = build_pdf_bytes(title=title, markdown_content=payload.content, subtitle=payload.subtitle.strip())
            saved = agent.files.save_file(
                user_id=current_user["user_id"],
                filename=f"{stem}.pdf",
                mime_type="application/pdf",
                content=raw,
            )
        return {"file": saved}

    # ================= PROJECTS (WORKSPACES / FOLDERS) =================

    @app.get("/api/projects")
    def list_projects(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        return {"projects": app.state.agent.projects.list_projects(current_user["user_id"])}

    @app.post("/api/projects", status_code=status.HTTP_201_CREATED)
    def create_project(
        payload: CreateProjectRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        try:
            proj = app.state.agent.projects.create_project(
                user_id=current_user["user_id"], name=payload.name, description=payload.description
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"project": proj}

    @app.delete("/api/projects/{project_id}")
    def delete_project(
        project_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        if not app.state.agent.projects.delete_project(current_user["user_id"], project_id):
            raise HTTPException(status_code=404, detail="Project not found.")
        return {"deleted": project_id}

    # ================= REMINDERS / DAILY GOALS =================

    @app.get("/api/reminders")
    def list_reminders(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        return {"reminders": app.state.agent.reminders.list_reminders(current_user["user_id"])}

    @app.post("/api/reminders", status_code=status.HTTP_201_CREATED)
    def create_reminder(
        payload: CreateReminderRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        try:
            rem = app.state.agent.reminders.create_reminder(
                user_id=current_user["user_id"], title=payload.title, due_at=payload.due_at
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"reminder": rem}

    @app.patch("/api/reminders/{reminder_id}")
    def update_reminder(
        reminder_id: str,
        payload: UpdateReminderRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        if not app.state.agent.reminders.set_done(current_user["user_id"], reminder_id, payload.done):
            raise HTTPException(status_code=404, detail="Reminder not found.")
        return {"reminder_id": reminder_id, "done": payload.done}

    @app.delete("/api/reminders/{reminder_id}")
    def delete_reminder(
        reminder_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        if not app.state.agent.reminders.delete_reminder(current_user["user_id"], reminder_id):
            raise HTTPException(status_code=404, detail="Reminder not found.")
        return {"deleted": reminder_id}

    # ================= CUSTOM SURYA AGENTS (GEMS) =================

    @app.get("/api/gems")
    def list_gems(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        return {"gems": agent.gems.list_gems(current_user["user_id"])}

    @app.post("/api/gems", status_code=status.HTTP_201_CREATED)
    def create_gem(
        payload: CreateGemRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        try:
            gem = agent.gems.create_gem(
                user_id=current_user["user_id"],
                name=payload.name,
                description=payload.description,
                instructions=payload.instructions,
                default_mode=payload.default_mode,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"gem": gem}

    @app.delete("/api/gems/{gem_id}")
    def delete_gem(
        gem_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.gems.delete_gem(current_user["user_id"], gem_id):
            raise HTTPException(status_code=404, detail="Custom agent not found.")
        return {"deleted": gem_id}

    @app.get("/api/files/{file_id}")
    def get_generated_file(
        file_id: str,
        download: bool = Query(default=False),
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> Response:
        agent: ProjectAgent = app.state.agent
        rec = agent.files.get_file(current_user["user_id"], file_id)
        if not rec:
            raise HTTPException(status_code=404, detail="Generated file not found.")
        mime = str(rec["mime_type"])
        is_image = mime in {"image/png", "image/jpeg", "image/webp", "image/gif"}
        disposition = "inline" if (is_image and not download) else "attachment"
        safe_name = rec["filename"].replace('"', "")
        return Response(
            content=rec["content"],
            media_type=mime,
            headers={
                "Content-Disposition": f'{disposition}; filename="{safe_name}"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, max-age=300",
            },
        )

    @app.delete("/api/files/{file_id}")
    def delete_generated_file(
        file_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.files.delete_file(current_user["user_id"], file_id):
            raise HTTPException(status_code=404, detail="Generated file not found.")
        return {"deleted": file_id}

    # ================= CROSS-CHAT MEMORIES & USAGE =================

    @app.get("/api/memories")
    def list_memories(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        return {"memories": agent.memories.list_memories(current_user["user_id"])}

    @app.post("/api/memories", status_code=status.HTTP_201_CREATED)
    def add_memory(
        payload: MemoryRequest,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict:
        agent: ProjectAgent = app.state.agent
        try:
            mem = agent.memories.add_memory(current_user["user_id"], payload.fact)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"memory": mem}

    @app.delete("/api/memories/{memory_id}")
    def delete_memory(
        memory_id: str,
        current_user: dict[str, str] = Depends(get_current_user),
    ) -> dict[str, str]:
        agent: ProjectAgent = app.state.agent
        if not agent.memories.delete_memory(current_user["user_id"], memory_id):
            raise HTTPException(status_code=404, detail="Memory not found.")
        return {"deleted": memory_id}

    @app.get("/api/usage")
    def get_usage(current_user: dict[str, str] = Depends(get_current_user)) -> dict:
        agent: ProjectAgent = app.state.agent
        billing: BillingStore = app.state.billing
        uid = current_user["user_id"]
        sub = billing.get_subscription(uid, is_admin=(current_user.get("role") == "admin"))
        return {
            "usage": agent.usage.get_user_summary(uid),
            "subscription": sub,
            "image_quota": agent.files.get_daily_image_quota(
                uid, daily_limit=sub.get("daily_image_limit", app.state.settings.daily_image_limit)
            ),
        }

    return app


app = create_app()
