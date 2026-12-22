import logging
import smtplib
from email.message import EmailMessage
from app.config import Settings

logger = logging.getLogger("surya.email")


def _send_email(
    settings: Settings,
    to_email: str,
    subject: str,
    body: str,
    attachment_bytes: bytes | None = None,
    attachment_filename: str = "",
) -> bool:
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
    if attachment_bytes and attachment_filename:
        msg.add_attachment(
            attachment_bytes,
            maintype="application",
            subtype="pdf",
            filename=attachment_filename,
        )

    pw = (
        settings.smtp_pass.replace(" ", "")
        if "gmail" in settings.smtp_host.lower()
        else settings.smtp_pass
    )
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            if settings.smtp_user and pw:
                server.login(settings.smtp_user, pw)
            server.send_message(msg)
    else:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            if settings.smtp_user and pw:
                server.login(settings.smtp_user, pw)
            server.send_message(msg)
    return True


def send_password_reset_email(settings: Settings, to_email: str, reset_token: str) -> bool:
    """Send a password reset token via SMTP when configured (never crashes caller)."""
    try:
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
    except Exception as exc:
        logger.error("Failed to send password reset email to %s: %s", to_email, exc)
        return False


def send_verification_email(settings: Settings, to_email: str, code: str) -> bool:
    """Send an account email verification code via SMTP when configured (never crashes caller)."""
    try:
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
    except Exception as exc:
        logger.error("Failed to send verification email to %s: %s", to_email, exc)
        return False


def send_payment_receipt_email(
    settings: Settings,
    to_email: str,
    plan_name: str,
    order_id: str,
    payment_id: str,
    amount_inr: int | float,
    invoice_pdf_bytes: bytes | None = None,
    invoice_no: str = "",
) -> bool:
    """Send a payment receipt email (with PDF invoice attached) after a Razorpay upgrade."""
    try:
        fname = f"SuryaAI-Invoice-{invoice_no or order_id[-8:]}.pdf"
        return _send_email(
            settings=settings,
            to_email=to_email,
            subject=f"Surya AI — Invoice & Receipt ({plan_name})",
            body=(
                f"Thank you for upgrading to {plan_name} on Surya AI!\n\n"
                f"Invoice #: {invoice_no or order_id}\n"
                f"Plan: {plan_name}\n"
                f"Amount Paid: Rs. {amount_inr}\n"
                f"Razorpay Order ID: {order_id}\n"
                f"Razorpay Payment ID: {payment_id}\n\n"
                "Your upgraded plan is active for 30 days. Your detailed PDF invoice is attached "
                "(and always downloadable under Upgrade Plan -> Billing & Invoices).\n\n"
                f"Support: {settings.support_email}\n"
                "— Surya AI Billing"
            ),
            attachment_bytes=invoice_pdf_bytes,
            attachment_filename=fname if invoice_pdf_bytes else "",
        )
    except Exception as exc:
        logger.warning("Could not send payment receipt to %s: %s", to_email, exc)
        return False
