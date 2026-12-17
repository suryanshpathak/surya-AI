import logging
import smtplib
from email.message import EmailMessage
from app.config import Settings

logger = logging.getLogger("surya.email")


def _send_email(settings: Settings, to_email: str, subject: str, body: str) -> bool:
    if not settings.smtp_host:
        logger.warning(
            "SMTP_HOST is not configured. Email '%s' for %s was not sent over SMTP.",
            subject,
            to_email,
        )
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = settings.smtp_from or settings.smtp_user or "no-reply@surya-ai.local"
    msg["To"] = to_email
    msg.set_content(body)

    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
        server.starttls()
        if settings.smtp_user and settings.smtp_pass:
            server.login(settings.smtp_user, settings.smtp_pass)
        server.send_message(msg)
    return True


def send_password_reset_email(settings: Settings, to_email: str, reset_token: str) -> bool:
    """Send a password reset token via SMTP when configured."""
    return _send_email(
        settings=settings,
        to_email=to_email,
        subject="Surya AI — Password Reset Code",
        body=(
            "Hello,\n\n"
            "You requested a password reset for your Surya AI account.\n\n"
            f"Reset Token: {reset_token}\n\n"
            "This token expires in 15 minutes. If you did not request this, please ignore this email.\n\n"
            "— Surya AI Security"
        ),
    )


def send_verification_email(settings: Settings, to_email: str, code: str) -> bool:
    """Send an account email verification code via SMTP when configured."""
    return _send_email(
        settings=settings,
        to_email=to_email,
        subject="Surya AI — Verify Your Email",
        body=(
            "Welcome to Surya AI!\n\n"
            f"Your email verification code is: {code}\n\n"
            "This code expires in 15 minutes.\n\n"
            "— Surya AI Security"
        ),
    )
