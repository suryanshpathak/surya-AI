import hashlib
import hmac
import io
import json
import zipfile
from pathlib import Path
from fastapi.testclient import TestClient as _BaseTestClient


class TestClient(_BaseTestClient):
    """TestClient mirroring browser fetch() by echoing surya_csrf cookie into X-CSRF-Token."""

    def request(self, method, url, *args, **kwargs):
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            csrf = self.cookies.get("surya_csrf")
            headers = dict(kwargs.get("headers") or {})
            if csrf and not any(k.lower() == "x-csrf-token" for k in headers):
                headers["X-CSRF-Token"] = csrf
                kwargs["headers"] = headers
        return super().request(method, url, *args, **kwargs)

    def stream(self, method, url, *args, **kwargs):
        if method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            csrf = self.cookies.get("surya_csrf")
            headers = dict(kwargs.get("headers") or {})
            if csrf and not any(k.lower() == "x-csrf-token" for k in headers):
                headers["X-CSRF-Token"] = csrf
                kwargs["headers"] = headers
        return super().stream(method, url, *args, **kwargs)
from langchain_core.messages import AIMessage

from app.agent import ProjectAgent
from app.auth import UserStore
from app.billing import BillingStore
from app.config import Settings
from app.db import normalize_postgres_url
from app.memory import NoteStore, export_json_backup
from app.ratelimit import SlidingWindowLimiter
from app.server import create_app
from app.tools import (
    active_api_key,
    active_daily_image_limit,
    active_doc_store,
    active_file_store,
    active_generated_files,
    active_user_id,
    calculate,
    fetch_webpage,
    generate_image,
    generate_pdf,
    list_my_documents,
    list_notes,
    read_my_document,
    read_note,
    run_python_code,
    save_note,
    search_my_documents,
)


class FakeChatModel:
    """Deterministic test double simulating multi-turn topic-aware replies with usage metadata."""

    def __init__(self) -> None:
        self.calls: list[list] = []

    def bind_tools(self, _tools):
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        system_text = messages[0].content
        history_count = len([m for m in messages[1:] if m.type == "human"])
        last_user = messages[-1].content
        if isinstance(last_user, list):
            last_user = " ".join(b.get("text", "[img]") for b in last_user if isinstance(b, dict))
        return AIMessage(
            content=f"turn={history_count}|sys={system_text}|reply_to={last_user}",
            usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
        )


def make_test_settings(tmp_path: Path, free_limit: int = 15, admin_email: str = "") -> Settings:
    notes_dir = tmp_path / "notes"
    uploads_dir = tmp_path / "uploads"
    notes_dir.mkdir(parents=True, exist_ok=True)
    uploads_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        google_api_key="test-key",
        gemini_model="gemini-3.5-flash-lite",
        model_engines={
            "surya-mini": "gemini-3.5-flash-lite",
            "surya-core": "gemini-3.5-flash-lite",
            "surya-ultra": "gemini-3.5-flash-lite",
        },
        auth_secret="test-auth-secret-1234567890",
        db_path=tmp_path / "test_chat.db",
        notes_dir=notes_dir,
        uploads_dir=uploads_dir,
        allowed_origins=("http://127.0.0.1:8000",),
        cookie_secure=False,
        free_message_limit=free_limit,
        razorpay_key_id="",
        razorpay_key_secret="",
        razorpay_webhook_secret="",
        admin_email=admin_email,
        smtp_host="",
        smtp_port=587,
        smtp_user="",
        smtp_pass="",
        smtp_from="",
        support_email="support@surya-ai.local",
        max_recent_messages=24,
    )


def test_tools_user_isolated_notes_python_and_ssrf(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("app.tools.NOTES_DIR", tmp_path / "notes")

    assert calculate.invoke({"expression": "12 * (4 + 3)"}) == "84"
    assert "6" in run_python_code.invoke({"code": "print(sum([1, 2, 3]))"})
    assert "Blocked URL" in fetch_webpage.invoke({"url": "http://127.0.0.1:8000/api/health"})

    tok_a = active_user_id.set("user-a")
    try:
        assert "Saved note" in save_note.invoke({"title": "Roadmap", "content": "User A secret"})
        assert read_note.invoke({"title": "Roadmap"}) == "User A secret"
        assert "roadmap" in list_notes.invoke({})
    finally:
        active_user_id.reset(tok_a)

    tok_b = active_user_id.set("user-b")
    try:
        assert "No note found" in read_note.invoke({"title": "Roadmap"})
        assert list_notes.invoke({}) == "No notes saved yet."
    finally:
        active_user_id.reset(tok_b)


def test_rate_limiter() -> None:
    limiter = SlidingWindowLimiter(max_requests=2, window_seconds=60)
    assert limiter.allow("k1")[0] is True
    assert limiter.allow("k1")[0] is True
    allowed, retry = limiter.allow("k1")
    assert allowed is False
    assert retry >= 1


def test_persistent_memory_and_cross_chat_facts(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)

    agent1 = ProjectAgent(settings=settings, llm=FakeChatModel())
    agent1.memories.add_memory("u1", "Prefers concise Python examples")
    reply1 = agent1.chat(session_id="proj-1", message="First message", topic="FastAPI", user_id="u1")
    assert "turn=1" in reply1
    assert "Prefers concise Python examples" in reply1
    agent1.close()

    agent2 = ProjectAgent(settings=settings, llm=FakeChatModel())
    reply2 = agent2.chat(session_id="proj-1", message="Follow up", topic="FastAPI", user_id="u1")
    assert "turn=2" in reply2
    assert len(agent2.get_history("proj-1")) == 4
    agent2.close()


def test_full_auth_rag_streaming_export_reset_and_isolation(tmp_path: Path, monkeypatch) -> None:
    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    sent_tokens: list[str] = []

    def _capture_email(_settings, _to_email: str, token: str) -> bool:
        sent_tokens.append(token)
        return True

    monkeypatch.setattr("app.server.send_password_reset_email", _capture_email)

    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/health").json()["name"] == "Surya AI"
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/chat", json={"message": "Hello"}).status_code == 401

        # Sign up + Log in User A
        assert client.post(
            "/api/auth/signup",
            json={"name": "Alice", "email": "Alice@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "Password123"},
        ).status_code == 200

        # Upload & search private RAG document
        upload_res = client.post(
            "/api/documents",
            files={"file": ("project_spec.txt", b"Surya AI uses SQLite and LangGraph for memory.", "text/plain")},
        )
        assert upload_res.status_code == 201
        doc_id = upload_res.json()["document"]["doc_id"]
        assert len(client.get("/api/documents").json()["documents"]) == 1
        matches = agent.documents.search("alice", "SQLite")
        assert matches == []  # stored under Alice's real user_id, not literal "alice"

        me = client.get("/api/auth/me").json()["user"]
        real_matches = agent.documents.search(me["user_id"], "LangGraph")
        assert len(real_matches) == 1
        assert "project_spec.txt" == real_matches[0]["filename"]

        # Cross-chat memory & usage endpoints
        mem_res = client.post("/api/memories", json={"fact": "User works on Surya AI"})
        assert mem_res.status_code == 201
        mem_id = mem_res.json()["memory"]["memory_id"]
        assert len(client.get("/api/memories").json()["memories"]) == 1

        # Stream chat via SSE (verify keepalive headers + initial processing status)
        with client.stream("POST", "/api/chat/stream", json={"message": "Stream hello", "topic": "RAG"}) as s_resp:
            assert s_resp.status_code == 200
            assert "no-cache" in s_resp.headers.get("cache-control", "")
            assert s_resp.headers.get("x-accel-buffering") == "no"
            raw_stream = "".join(s_resp.iter_text())
        events = [json.loads(line[6:]) for line in raw_stream.splitlines() if line.startswith("data: ")]
        assert any(e["type"] == "status" and "Processing" in e["text"] for e in events)
        done_evt = [e for e in events if e["type"] == "done"][-1]
        sid = done_evt["session_id"]
        assert "User works on Surya AI" in done_evt["reply"]

        # Rename, search, export, regenerate, and usage
        assert client.patch(f"/api/sessions/{sid}", json={"title": "RAG Study"}).status_code == 200
        assert len(client.get("/api/sessions?q=RAG").json()["sessions"]) == 1
        export_res = client.get(f"/api/sessions/{sid}/export")
        assert export_res.status_code == 200
        assert "# RAG Study" in export_res.text

        regen_res = client.post(f"/api/sessions/{sid}/regenerate")
        assert regen_res.status_code == 200
        assert "turn=1" in regen_res.json()["reply"]

        usage = client.get("/api/usage").json()["usage"]
        assert usage["requests"] >= 2
        assert usage["total_tokens"] >= 30

        # User B isolation check (documents, memories, sessions)
        with TestClient(app) as client_b:
            assert client_b.post(
                "/api/auth/signup",
                json={"name": "Bob", "email": "bob@example.com", "password": "Password123"},
            ).status_code == 201
            assert client_b.post(
                "/api/auth/login",
                json={"email": "bob@example.com", "password": "Password123"},
            ).status_code == 200
            assert client_b.get("/api/documents").json()["documents"] == []
            assert client_b.get("/api/memories").json()["memories"] == []
            assert client_b.delete(f"/api/documents/{doc_id}").status_code == 404
            assert client_b.delete(f"/api/memories/{mem_id}").status_code == 404
            assert client_b.get(f"/api/sessions/{sid}").status_code == 404

        # Password reset flow (never leaks reset_token in HTTP response)
        forgot = client.post("/api/auth/forgot-password", json={"email": "alice@example.com"}).json()
        assert "reset_token" not in forgot
        assert len(sent_tokens) == 1
        assert client.post(
            "/api/auth/reset-password",
            json={"token": sent_tokens[0], "new_password": "NewPassword456"},
        ).status_code == 200
        assert client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "NewPassword456"},
        ).status_code == 200

        # Cleanup
        assert client.delete(f"/api/documents/{doc_id}").status_code == 200
        assert client.delete(f"/api/memories/{mem_id}").status_code == 200
        assert client.delete(f"/api/sessions/{sid}").status_code == 200
        assert client.post("/api/auth/logout").status_code == 200

    users.close()
    agent.close()



def test_surya_models_quota_restriction_and_razorpay_upgrade(tmp_path: Path, monkeypatch) -> None:
    settings = make_test_settings(tmp_path, free_limit=2)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Pay User", "email": "pay@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "pay@example.com", "password": "Password123"},
        ).status_code == 200

        plans = client.get("/api/billing/plans").json()
        assert [m["model_id"] for m in plans["models"]] == ["surya-mini", "surya-core", "surya-ultra"]
        assert plans["subscription"]["tier"] == "free"
        assert plans["razorpay_configured"] is False

        # Locked paid model rejected with 402
        locked = client.post("/api/chat", json={"message": "Hi", "model_id": "surya-core"})
        assert locked.status_code == 402
        assert locked.json()["code"] == "MODEL_LOCKED"

        # Vision on free tier rejected with 402
        vision_locked = client.post(
            "/api/chat",
            json={
                "message": "Describe image",
                "model_id": "surya-mini",
                "images": [{"mime_type": "image/png", "data": "AAAA"}],
            },
        )
        assert vision_locked.status_code == 402
        assert vision_locked.json()["code"] == "VISION_LOCKED"

        # Use up 2 free messages, 3rd triggers QUOTA_EXCEEDED
        assert client.post("/api/chat", json={"message": "Msg 1", "model_id": "surya-mini"}).status_code == 200
        assert client.post("/api/chat", json={"message": "Msg 2", "model_id": "surya-mini"}).status_code == 200
        quota_hit = client.post("/api/chat", json={"message": "Msg 3", "model_id": "surya-mini"})
        assert quota_hit.status_code == 402
        assert quota_hit.json()["code"] == "QUOTA_EXCEEDED"

        # Without Razorpay keys configured, create-order refuses fake upgrades with 503
        unconfigured = client.post("/api/billing/create-order", json={"plan_id": "surya-core"})
        assert unconfigured.status_code == 503

        # Configure real Razorpay keys and mock Razorpay Orders API response
        rzp_secret = "rzp_test_secret_abc"
        wh_secret = "rzp_wh_secret_xyz"
        billing.settings = Settings(
            **{
                **settings.__dict__,
                "razorpay_key_id": "rzp_test_key_123",
                "razorpay_key_secret": rzp_secret,
                "razorpay_webhook_secret": wh_secret,
            }
        )

        class _MockRzpResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"id": "order_rzp_core_001"}

        def _mock_post(_self, url, **_kwargs):
            assert url == "https://api.razorpay.com/v1/orders"
            return _MockRzpResp()

        monkeypatch.setattr("app.billing.httpx.Client.post", _mock_post)

        order = client.post("/api/billing/create-order", json={"plan_id": "surya-core"}).json()
        assert order["order_id"] == "order_rzp_core_001"
        assert order["amount"] == 29900
        assert order["currency"] == "INR"

        # Reject bad signature
        bad_sig = client.post(
            "/api/billing/verify-payment",
            json={
                "razorpay_order_id": "order_rzp_core_001",
                "razorpay_payment_id": "pay_rzp_111",
                "razorpay_signature": "bad_signature",
            },
        )
        assert bad_sig.status_code == 400

        # Accept valid Razorpay HMAC-SHA256 signature -> unlocks Surya Core + vision
        valid_sig = hmac.new(
            rzp_secret.encode("utf-8"),
            b"order_rzp_core_001|pay_rzp_111",
            hashlib.sha256,
        ).hexdigest()
        good_sig = client.post(
            "/api/billing/verify-payment",
            json={
                "razorpay_order_id": "order_rzp_core_001",
                "razorpay_payment_id": "pay_rzp_111",
                "razorpay_signature": valid_sig,
            },
        )
        assert good_sig.status_code == 200
        assert good_sig.json()["subscription"]["plan_id"] == "surya-core"

        ok_core = client.post(
            "/api/chat",
            json={
                "message": "Now using Surya Core with image",
                "model_id": "surya-core",
                "images": [{"mime_type": "image/png", "data": "AAAA"}],
            },
        )
        assert ok_core.status_code == 200
        assert "Surya Core" in ok_core.json()["reply"]

        # Test Razorpay Webhook upgrading to Surya Ultra
        me = client.get("/api/auth/me").json()["user"]
        billing.db.execute(
            "INSERT INTO payment_orders (order_id, user_id, plan_id, amount_paise, currency, mode, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("order_rzp_ultra_002", me["user_id"], "surya-ultra", 79900, "INR", "razorpay", "created", "2026-12-17T00:00:00+00:00"),
            commit=True,
        )

        wh_payload = json.dumps(
            {
                "event": "payment.captured",
                "payload": {"payment": {"entity": {"id": "pay_rzp_222", "order_id": "order_rzp_ultra_002"}}},
            }
        ).encode("utf-8")
        wh_sig = hmac.new(wh_secret.encode("utf-8"), wh_payload, hashlib.sha256).hexdigest()

        assert client.post(
            "/api/billing/webhook",
            content=wh_payload,
            headers={"X-Razorpay-Signature": "wrong"},
        ).status_code == 400
        wh_ok = client.post(
            "/api/billing/webhook",
            content=wh_payload,
            headers={"X-Razorpay-Signature": wh_sig},
        )
        assert wh_ok.status_code == 200
        assert wh_ok.json()["status"] == "activated"
        assert client.get("/api/billing/plans").json()["subscription"]["plan_id"] == "surya-ultra"

        # Verify expired subscription automatically locks paid model again
        billing.db.execute(
            "UPDATE user_subscriptions SET expires_at = ? WHERE user_id = ?",
            ("2020-01-01T00:00:00+00:00", me["user_id"]),
            commit=True,
        )
        expired_check = client.post("/api/chat", json={"message": "Expired?", "model_id": "surya-ultra"})
        assert expired_check.status_code == 402
        assert expired_check.json()["code"] == "MODEL_LOCKED"

    billing.close()
    users.close()
    agent.close()



def test_xlsx_vector_rag_share_and_feedback(tmp_path: Path, monkeypatch) -> None:
    settings = make_test_settings(tmp_path, admin_email="admin@example.com")
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path, admin_email=settings.admin_email)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Admin", "email": "admin@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "admin@example.com", "password": "Password123"},
        ).status_code == 200

        # Upload minimal .xlsx file and verify sqlite-vec hybrid retrieval
        xlsx_buf = io.BytesIO()
        with zipfile.ZipFile(xlsx_buf, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<si><t>QuarterlyRevenue</t></si><si><t>950000</t></si>"
                "</sst>",
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                '<sheetData><row><c t="s"><v>0</v></c><c t="s"><v>1</v></c></row></sheetData>'
                "</worksheet>",
            )
        assert agent.documents._vec_enabled is True
        up_xlsx = client.post(
            "/api/documents",
            files={
                "file": (
                    "metrics.xlsx",
                    xlsx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert up_xlsx.status_code == 201
        me = client.get("/api/auth/me").json()["user"]
        found = agent.documents.search(me["user_id"], "QuarterlyRevenue")
        assert len(found) == 1
        assert "950000" in found[0]["content"]

        # Chat + feedback + shareable read-only link
        chat_res = client.post("/api/chat", json={"message": "Summarize revenue", "topic": "Finance"})
        assert chat_res.status_code == 200
        sid = chat_res.json()["session_id"]

        fb = client.post(f"/api/sessions/{sid}/feedback", json={"message_index": 0, "rating": 1})
        assert fb.status_code == 200
        detail = client.get(f"/api/sessions/{sid}").json()
        assert detail["feedback"] == {"0": 1}

        ov = client.get("/api/admin/overview").json()
        assert ov["summary"]["likes"] == 1
        assert ov["summary"]["dislikes"] == 0

        share = client.post(f"/api/sessions/{sid}/share").json()
        with TestClient(app) as anon_client:
            public_page = anon_client.get(share["share_url"])
            assert public_page.status_code == 200
            assert "Summarize revenue" in public_page.text

        assert client.delete(f"/api/sessions/{sid}/share").status_code == 200
        assert client.get(share["share_url"]).status_code == 404

    billing.close()
    users.close()
    agent.close()



def test_email_verification_and_google_oauth(tmp_path: Path, monkeypatch) -> None:
    base = make_test_settings(tmp_path)
    settings = Settings(
        **{
            **base.__dict__,
            "require_email_verification": True,
            "google_client_id": "gid-123",
            "google_client_secret": "gsec-456",
            "google_redirect_uri": "http://127.0.0.1:8000/api/auth/google/callback",
        }
    )
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(
        settings.db_path,
        admin_email=settings.admin_email,
        require_email_verification=True,
    )
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    codes: list[str] = []
    monkeypatch.setattr(
        "app.server.send_verification_email",
        lambda _s, _to, code: codes.append(code) or True,
    )

    with TestClient(app) as client:
        assert client.get("/api/health").json()["google_oauth_configured"] == "yes"

        su = client.post(
            "/api/auth/signup",
            json={"name": "Verify User", "email": "verify@example.com", "password": "Password123"},
        )
        assert su.status_code == 201
        assert su.json()["requires_verification"] is True
        assert len(codes) == 1

        # NOT registered in users until email is verified
        assert users.list_users() == []

        # Blocked before verifying email (account does not exist yet)
        assert client.post(
            "/api/auth/login",
            json={"email": "verify@example.com", "password": "Password123"},
        ).status_code == 401

        # Verify code registers the account in users, then login succeeds
        assert client.post(
            "/api/auth/verify-email",
            json={"email": "verify@example.com", "code": codes[0]},
        ).status_code == 200
        assert [u["email"] for u in users.list_users()] == ["verify@example.com"]
        assert client.post(
            "/api/auth/login",
            json={"email": "verify@example.com", "password": "Password123"},
        ).status_code == 200

        # Google OAuth redirect & callback
        with TestClient(app) as oauth_client:
            start = oauth_client.get("/api/auth/google/login", follow_redirects=False)
            assert start.status_code == 302
            state_cookie = oauth_client.cookies.get("surya_oauth_state")
            assert state_cookie

            class _MockResp:
                def __init__(self, data):
                    self._data = data

                def raise_for_status(self):
                    return None

                def json(self):
                    return self._data

            monkeypatch.setattr(
                "app.server.httpx.Client.post",
                lambda _s, _u, **_k: _MockResp({"access_token": "google-tok"}),
            )
            monkeypatch.setattr(
                "app.server.httpx.Client.get",
                lambda _s, _u, **_k: _MockResp({"email": "guser@example.com", "name": "Google User"}),
            )

            cb = oauth_client.get(
                f"/api/auth/google/callback?code=authcode&state={state_cookie}",
                follow_redirects=False,
            )
            assert cb.status_code == 302
            me = oauth_client.get("/api/auth/me")
            assert me.status_code == 200
            assert me.json()["user"]["email"] == "guser@example.com"

    billing.close()
    users.close()
    agent.close()



def test_admin_dashboard_docx_rag_policies_and_order_sync(tmp_path: Path, monkeypatch) -> None:
    settings = make_test_settings(tmp_path, admin_email="boss@example.com")
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path, admin_email=settings.admin_email)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        # Compliance policy pages, security headers & robots.txt
        robots = client.get("/robots.txt")
        assert robots.status_code == 200
        assert "Disallow: /api/" in robots.text
        assert robots.headers.get("X-Content-Type-Options") == "nosniff"
        assert robots.headers.get("X-Frame-Options") == "DENY"

        for path in ("/policies/terms", "/policies/privacy", "/policies/refund", "/policies/contact"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert "Surya AI" in resp.text

        # Regular user signup/login -> blocked from /api/admin/*
        assert client.post(
            "/api/auth/signup",
            json={"name": "Regular", "email": "reg@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "reg@example.com", "password": "Password123"},
        ).status_code == 200
        assert client.get("/api/admin/overview").status_code == 403
        assert client.post("/api/admin/backup").status_code == 403

        # Upload a .docx file and search it
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w") as zf:
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Surya DOCX specification key is TITAN-42.</w:t></w:r></w:p></w:body>"
                "</w:document>",
            )
        up = client.post(
            "/api/documents",
            files={
                "file": (
                    "spec.docx",
                    docx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert up.status_code == 201
        reg_me = client.get("/api/auth/me").json()["user"]
        assert agent.documents.search(reg_me["user_id"], "TITAN-42")[0]["filename"] == "spec.docx"

        # Persona selection reflected in system prompt
        persona_reply = client.post(
            "/api/chat",
            json={"message": "Write helper", "persona": "coder"},
        )
        assert persona_reply.status_code == 200
        assert "senior software engineer persona" in persona_reply.json()["reply"]

        # Test server-to-server Razorpay order sync recovery
        billing.settings = Settings(
            **{
                **settings.__dict__,
                "razorpay_key_id": "rzp_test_key_123",
                "razorpay_key_secret": "rzp_test_secret_abc",
            }
        )
        billing.db.execute(
            "INSERT INTO payment_orders (order_id, user_id, plan_id, amount_paise, currency, mode, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("order_sync_001", reg_me["user_id"], "surya-core", 29900, "INR", "razorpay", "created", "2026-12-17T00:00:00+00:00"),
            commit=True,
        )

        class _MockPaymentsResp:
            def raise_for_status(self):
                return None

            def json(self):
                return {"items": [{"id": "pay_sync_999", "status": "captured", "amount": 29900, "currency": "INR"}]}

        monkeypatch.setattr("app.billing.httpx.Client.get", lambda _s, _u, **_k: _MockPaymentsResp())
        synced = client.post("/api/billing/orders/order_sync_001/sync")
        assert synced.status_code == 200
        assert synced.json()["status"] == "paid"
        assert synced.json()["subscription"]["plan_id"] == "surya-core"

        # Admin signup/login -> manages users and grants Surya Ultra
        with TestClient(app) as admin_client:
            assert admin_client.post(
                "/api/auth/signup",
                json={"name": "Boss", "email": "boss@example.com", "password": "Password123"},
            ).status_code == 201
            login_admin = admin_client.post(
                "/api/auth/login",
                json={"email": "boss@example.com", "password": "Password123"},
            )
            assert login_admin.status_code == 200
            assert login_admin.json()["user"]["role"] == "admin"

            ov = admin_client.get("/api/admin/overview")
            assert ov.status_code == 200
            assert ov.json()["summary"]["total_users"] == 2
            assert ov.json()["summary"]["revenue_inr"] == 299

            grant = admin_client.post(
                f"/api/admin/users/{reg_me['user_id']}/plan",
                json={"plan_id": "surya-ultra"},
            )
            assert grant.status_code == 200
            assert grant.json()["subscription"]["plan_id"] == "surya-ultra"

            bk = admin_client.post("/api/admin/backup")
            assert bk.status_code == 200
            assert bk.json()["size_bytes"] > 0
            dl = admin_client.get("/api/admin/backup")
            assert dl.status_code == 200
            assert dl.content.startswith(b"SQLite format 3")

    billing.close()
    users.close()
    agent.close()



def test_db_notes_isolation_and_postgres_url_helper(tmp_path: Path) -> None:
    assert normalize_postgres_url("postgres://u:p@h/db") == "postgresql://u:p@h/db"
    assert (
        normalize_postgres_url("postgresql://postgres:pa@ss@db.demo.supabase.co:5432/postgres")
        == "postgresql://postgres:pa%40ss@db.demo.supabase.co:5432/postgres?sslmode=require"
    )

    notes = NoteStore(tmp_path / "notes.db")
    notes.save_note("u1", "todo", "Deploy Postgres")
    assert notes.read_note("u1", "todo") == "Deploy Postgres"
    assert notes.read_note("u2", "todo") is None
    assert notes.list_notes("u1") == ["todo"]
    assert notes.list_notes("u2") == []

    snap = export_json_backup(notes.db, tmp_path / "backups")
    assert snap.exists()
    assert "Deploy Postgres" in snap.read_text(encoding="utf-8")
    notes.close()


def test_rag_doc_awareness_generic_queries_isolation_and_bad_uploads(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    # Multi-user vector isolation: User A uploads many chunks, User B uploads 1 chunk.
    large_text = "\n\n".join(f"Section {i}: alpha beta gamma delta epsilon " + ("x" * 700) for i in range(12))
    agent.documents.add_document("user-a", "large_a.txt", large_text.encode("utf-8"))
    agent.documents.add_document(
        "user-b",
        "resume_b.txt",
        b"Priya Nair is a backend engineer specializing in FastAPI and PostgreSQL.",
    )

    # Direct search for User B must still find User B's chunk
    b_hits = agent.documents.search("user-b", "FastAPI")
    assert len(b_hits) == 1
    assert b_hits[0]["filename"] == "resume_b.txt"

    # Generic query via search_my_documents returns doc inventory + opening chunks instead of "not found"
    t_uid = active_user_id.set("user-b")
    t_doc = active_doc_store.set(agent.documents)
    try:
        listed = list_my_documents.invoke({})
        assert "resume_b.txt" in listed
        assert "large_a.txt" not in listed

        read_res = read_my_document.invoke({"filename": "resume_b.txt"})
        assert "Priya Nair" in read_res

        generic_res = search_my_documents.invoke({"query": "summarize the uploaded document"})
        assert "resume_b.txt" in generic_res
        assert "Priya Nair" in generic_res
        assert "No documents have been uploaded" not in generic_res
    finally:
        active_doc_store.reset(t_doc)
        active_user_id.reset(t_uid)

    # System prompt injects the user's uploaded documents automatically
    reply = agent.chat(session_id="doc-s1", message="explain this file", user_id="user-b")
    assert "resume_b.txt" in reply
    assert "large_a.txt" not in reply

    # Upload validation returns 400 (never 500) for corrupt DOCX, legacy .doc, and empty files
    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Doc Tester", "email": "doc@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "doc@example.com", "password": "Password123"},
        ).status_code == 200

        legacy = client.post(
            "/api/documents",
            files={"file": ("old.doc", b"fake binary doc", "application/msword")},
        )
        assert legacy.status_code == 400
        assert ".docx" in legacy.json()["detail"]

        corrupt_docx = client.post(
            "/api/documents",
            files={
                "file": (
                    "broken.docx",
                    b"not a zip file",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert corrupt_docx.status_code == 400

        empty_txt = client.post(
            "/api/documents",
            files={"file": ("empty.txt", b"", "text/plain")},
        )
        assert empty_txt.status_code == 400

        # DOCX with header + body XML both extracted
        docx_buf = io.BytesIO()
        with zipfile.ZipFile(docx_buf, "w") as zf:
            zf.writestr(
                "word/header1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:p><w:r><w:t>HEADER-MARKER-77</w:t></w:r></w:p>"
                "</w:hdr>",
            )
            zf.writestr(
                "word/document.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                "<w:body><w:p><w:r><w:t>Body text about Project Surya.</w:t></w:r></w:p></w:body>"
                "</w:document>",
            )
        good_docx = client.post(
            "/api/documents",
            files={
                "file": (
                    "with_header.docx",
                    docx_buf.getvalue(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert good_docx.status_code == 201
        me = client.get("/api/auth/me").json()["user"]
        hdr_hits = agent.documents.search(me["user_id"], "HEADER-MARKER-77")
        assert len(hdr_hits) == 1
        assert "HEADER-MARKER-77" in hdr_hits[0]["content"]

    users.close()
    agent.close()



def test_generate_pdf_and_image_tools_endpoints_and_isolation(tmp_path: Path, monkeypatch) -> None:
    from PIL import Image
    from pypdf import PdfReader

    # Deterministic tiny PNG bytes for image generation mock
    img_buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(37, 99, 235)).save(img_buf, format="PNG")
    fake_png = img_buf.getvalue()

    monkeypatch.setattr(
        "app.tools.generate_image_bytes",
        lambda prompt, api_key, model="gemini-3.1-flash-lite-image", aspect_ratio="1:1", **_k: (fake_png, "image/png"),
    )

    class _PdfGenFakeLLM:
        def __init__(self) -> None:
            self.step = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            self.step += 1
            if self.step == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "generate_pdf",
                            "args": {
                                "title": "Updated Proposal",
                                "filename": "proposal_v2.pdf",
                                "content": "## Summary\n\nRevenue target updated to **Rs. 12 Lakh**.",
                            },
                            "id": "call_pdf_1",
                            "type": "tool_call",
                        }
                    ],
                )
            # Intentionally omit link to verify ProjectAgent._append_missing_file_links safety net
            return AIMessage(content="Here is your updated PDF proposal.")

    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=_PdfGenFakeLLM())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Creator", "email": "creator@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "creator@example.com", "password": "Password123"},
        ).status_code == 200
        creator = client.get("/api/auth/me").json()["user"]

        # Direct tool test: generate image then embed it into an updated PDF
        sink: list[dict] = []
        t_uid = active_user_id.set(creator["user_id"])
        t_fs = active_file_store.set(agent.files)
        t_sink = active_generated_files.set(sink)
        t_key = active_api_key.set("test-key")
        try:
            img_msg = generate_image.invoke({"prompt": "Clean blue geometric banner", "filename": "banner.png"})
            assert "Generated image 'banner.png'" in img_msg
            img_id = sink[0]["file_id"]

            pdf_msg = generate_pdf.invoke(
                {
                    "title": "Project Surya Report",
                    "subtitle": "Updated Edition",
                    "filename": "surya_report_updated.pdf",
                    "content": (
                        "# Overview\n\nUpdated with **Q4 metrics** and *new banner*.\n\n"
                        "| Metric | Value |\n| --- | --- |\n| Growth | 42% |\n\n"
                        "- Item one\n- Item two\n\n"
                        "```python\nprint('ok')\n```"
                    ),
                    "image_file_ids": [img_id],
                }
            )
            assert "Generated PDF 'surya_report_updated.pdf'" in pdf_msg
            pdf_id = sink[1]["file_id"]
        finally:
            active_api_key.reset(t_key)
            active_generated_files.reset(t_sink)
            active_file_store.reset(t_fs)
            active_user_id.reset(t_uid)

        # Listing and downloading generated files works for owner
        files_list = client.get("/api/files").json()["files"]
        assert len(files_list) == 2

        img_inline = client.get(f"/api/files/{img_id}")
        assert img_inline.status_code == 200
        assert img_inline.headers["content-type"] == "image/png"
        assert "inline" in img_inline.headers["content-disposition"]
        assert img_inline.content == fake_png

        img_dl = client.get(f"/api/files/{img_id}?download=1")
        assert img_dl.status_code == 200
        assert "attachment" in img_dl.headers["content-disposition"]

        pdf_dl = client.get(f"/api/files/{pdf_id}")
        assert pdf_dl.status_code == 200
        assert pdf_dl.headers["content-type"] == "application/pdf"
        assert "attachment" in pdf_dl.headers["content-disposition"]
        assert pdf_dl.content.startswith(b"%PDF")
        extracted = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf_dl.content)).pages)
        assert "Project Surya Report" in extracted
        assert "Q4 metrics" in extracted
        assert "42%" in extracted

        # Streaming chat emits `file` event and auto-appends download link even if model forgets
        with client.stream("POST", "/api/chat/stream", json={"message": "Update my proposal PDF"}) as s_resp:
            assert s_resp.status_code == 200
            raw_stream = "".join(s_resp.iter_text())
        events = [json.loads(line[6:]) for line in raw_stream.splitlines() if line.startswith("data: ")]
        file_evts = [e for e in events if e["type"] == "file"]
        done_evt = [e for e in events if e["type"] == "done"][-1]
        assert len(file_evts) == 1
        assert file_evts[0]["file"]["filename"] == "proposal_v2.pdf"
        assert f"/api/files/{file_evts[0]['file']['file_id']}" in done_evt["reply"]

        # Another user cannot view, download, or delete Creator's generated files
        with TestClient(app) as other:
            assert other.post(
                "/api/auth/signup",
                json={"name": "Other", "email": "other@example.com", "password": "Password123"},
            ).status_code == 201
            assert other.post(
                "/api/auth/login",
                json={"email": "other@example.com", "password": "Password123"},
            ).status_code == 200
            assert other.get("/api/files").json()["files"] == []
            assert other.get(f"/api/files/{pdf_id}").status_code == 404
            assert other.get(f"/api/files/{img_id}").status_code == 404
            assert other.delete(f"/api/files/{pdf_id}").status_code == 404

        # Owner can delete
        assert client.delete(f"/api/files/{img_id}").status_code == 200
        assert client.get(f"/api/files/{img_id}").status_code == 404

    users.close()
    agent.close()



def test_llm_503_retry_and_fallback_models(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("app.agent.time.sleep", lambda _s: None)
    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())

    class _OverloadedLLM:
        def __init__(self) -> None:
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            raise RuntimeError(
                "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'This model is currently experiencing high demand.', 'status': 'UNAVAILABLE'}}"
            )

    class _HealthyFallbackLLM:
        def invoke(self, _messages):
            return AIMessage(content="Recovered via fallback model!")

    overloaded = _OverloadedLLM()
    agent._llm_candidates["surya-mini"] = [
        ("gemini-3.5-flash-lite", overloaded),
        ("gemini-2.5-flash", _HealthyFallbackLLM()),
    ]
    reply = agent.chat(session_id="fb-1", message="Hello", user_id="u1")
    assert reply == "Recovered via fallback model!"
    assert overloaded.calls == 2  # retried primary once before falling back

    # If every model is overloaded, return a friendly error instead of raw JSON dict
    agent._llm_candidates["surya-mini"] = [
        ("gemini-3.5-flash-lite", _OverloadedLLM()),
        ("gemini-3.1-flash-lite", _OverloadedLLM()),
    ]
    try:
        agent.chat(session_id="fb-2", message="Hello", user_id="u1")
        raise AssertionError("Expected RuntimeError when all models fail")
    except RuntimeError as exc:
        assert "high demand" in str(exc).lower()
        assert "gemini-3.5-flash-lite (503)" in str(exc)
        assert "gemini-3.1-flash-lite (503)" in str(exc)
        assert "{'error':" not in str(exc)

    agent.close()


def test_daily_image_quota_20_per_day_and_isolation(tmp_path: Path, monkeypatch) -> None:
    from PIL import Image

    img_buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(16, 185, 129)).save(img_buf, format="PNG")
    fake_png = img_buf.getvalue()
    monkeypatch.setattr(
        "app.tools.generate_image_bytes",
        lambda prompt, api_key, model="gemini-3.1-flash-lite-image", aspect_ratio="1:1", **_k: (fake_png, "image/png"),
    )

    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Img User", "email": "imguser@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "imguser@example.com", "password": "Password123"},
        ).status_code == 200
        me = client.get("/api/auth/me").json()["user"]

        sink: list[dict] = []
        t_uid = active_user_id.set(me["user_id"])
        t_fs = active_file_store.set(agent.files)
        t_sink = active_generated_files.set(sink)
        t_key = active_api_key.set("test-key")
        t_lim = active_daily_image_limit.set(20)
        try:
            for i in range(20):
                out = generate_image.invoke({"prompt": f"test image {i}", "filename": f"img_{i}.png"})
                assert f"Daily image quota: {i + 1}/20 used" in out

            # Delete one generated image — must NOT reset the daily quota
            assert client.delete(f"/api/files/{sink[0]['file_id']}").status_code == 200

            # 21st image must be rejected with quota reached message
            blocked = generate_image.invoke({"prompt": "one too many", "filename": "img_21.png"})
            assert "quota reached (20/20" in blocked.lower()
            assert len(sink) == 20
        finally:
            active_daily_image_limit.reset(t_lim)
            active_api_key.reset(t_key)
            active_generated_files.reset(t_sink)
            active_file_store.reset(t_fs)
            active_user_id.reset(t_uid)

        # /api/files and /api/usage report quota reached accurately
        files_q = client.get("/api/files").json()["image_quota"]
        assert files_q == {"used": 20, "limit": 20, "remaining": 0, "reached": True, "unlimited": False}
        usage_q = client.get("/api/usage").json()["image_quota"]
        assert usage_q == {"used": 20, "limit": 20, "remaining": 0, "reached": True, "unlimited": False}

        # Paid unlimited tier (daily_limit=0) never reaches quota
        unlim_q = agent.files.get_daily_image_quota(me["user_id"], daily_limit=0)
        assert unlim_q["reached"] is False
        assert unlim_q["unlimited"] is True

        # Another user has their own fresh 0/20 quota
        assert agent.files.get_daily_image_quota("other-user-id", daily_limit=20) == {
            "used": 0,
            "limit": 20,
            "remaining": 20,
            "reached": False,
            "unlimited": False,
        }

    users.close()
    agent.close()



def test_cloudflare_workers_ai_image_generation(monkeypatch) -> None:
    import base64
    from PIL import Image
    from app.generators import generate_image_bytes

    jpg_buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(234, 88, 12)).save(jpg_buf, format="JPEG")
    raw_jpg = jpg_buf.getvalue()
    png_buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=(59, 130, 246)).save(png_buf, format="PNG")
    raw_png = png_buf.getvalue()

    captured: list[dict] = []

    class _FakeResp:
        def __init__(self, status_code=200, headers=None, content=b"", json_data=None, text=""):
            self.status_code = status_code
            self.headers = headers or {}
            self.content = content
            self._json = json_data or {}
            self.text = text

        def json(self):
            return self._json

    def _mock_post(_self, url, headers=None, json=None):
        captured.append({"url": url, "headers": headers, "json": json})
        if len(captured) == 1:
            return _FakeResp(
                headers={"content-type": "application/json"},
                json_data={"success": True, "result": {"image": base64.b64encode(raw_jpg).decode("ascii")}},
            )
        return _FakeResp(headers={"content-type": "image/png"}, content=raw_png)

    monkeypatch.setattr("app.generators.httpx.Client.post", _mock_post)

    # 1. JSON base64 JPEG response from flux-1-schnell
    out_bytes, mime = generate_image_bytes(
        prompt="A golden sunrise over mountains",
        api_key="",
        cf_account_id="acc_123",
        cf_api_token="tok_xyz",
    )
    assert out_bytes == raw_jpg
    assert mime == "image/jpeg"
    assert "acc_123/ai/run/@cf/black-forest-labs/flux-1-schnell" in captured[0]["url"]
    assert captured[0]["headers"]["Authorization"] == "Bearer tok_xyz"
    assert captured[0]["json"]["steps"] == 6
    assert "NO text" in captured[0]["json"]["prompt"]

    # 2. Direct binary image/png response support
    out_png, mime_png = generate_image_bytes(
        prompt="A blue robot",
        api_key="",
        cf_account_id="acc_123",
        cf_api_token="tok_xyz",
        cf_image_model="@cf/stabilityai/stable-diffusion-xl-base-1.0",
    )
    assert out_png == raw_png
    assert mime_png == "image/png"
    assert "steps" not in captured[1]["json"]

    # 3. Missing credentials raises helpful ValueError
    try:
        generate_image_bytes(prompt="No creds", api_key="")
        raise AssertionError("Expected ValueError when no provider is configured")
    except ValueError as exc:
        assert "CF_ACCOUNT_ID" in str(exc)


def test_edit_attached_image_tool_and_history_extraction(tmp_path: Path, monkeypatch) -> None:
    import base64
    from PIL import Image
    from app.generators import _resize_reference_image

    # 1. Verify reference image resizing caps both sides below 512px
    big_buf = io.BytesIO()
    Image.new("RGBA", (1200, 800), color=(30, 64, 175, 255)).save(big_buf, format="PNG")
    resized_bytes, resized_mime = _resize_reference_image(big_buf.getvalue(), max_side=511)
    assert resized_mime == "image/jpeg"
    resized_img = Image.open(io.BytesIO(resized_bytes))
    assert max(resized_img.size) <= 511

    # 2. Mock Cloudflare FLUX.2 Klein 4B multipart edit call
    out_buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(15, 23, 42)).save(out_buf, format="JPEG")
    edited_jpg = out_buf.getvalue()
    seen_calls: list[dict] = []

    class _FakeEditResp:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = ""

        def json(self):
            return {"success": True, "result": {"image": base64.b64encode(edited_jpg).decode("ascii")}}

    def _mock_post(_self, url, headers=None, data=None, files=None):
        seen_calls.append({"url": url, "headers": headers, "data": data, "files": files})
        return _FakeEditResp()

    monkeypatch.setattr("app.generators.httpx.Client.post", _mock_post)

    class _EditPhotoFakeLLM:
        def __init__(self) -> None:
            self.step = 0

        def bind_tools(self, _tools):
            return self

        def invoke(self, messages):
            self.step += 1
            if self.step == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "edit_attached_image",
                            "args": {
                                "prompt": "Keep face, replace beach background with office, add navy blazer",
                                "filename": "linkedin_headshot.jpg",
                            },
                            "id": "call_edit_1",
                            "type": "tool_call",
                        }
                    ],
                )
            return AIMessage(content="Your updated LinkedIn headshot is ready below!")

    base = make_test_settings(tmp_path)
    settings = Settings(
        **{
            **base.__dict__,
            "cf_account_id": "acc_edit_1",
            "cf_api_token": "tok_edit_1",
        }
    )
    agent = ProjectAgent(settings=settings, llm=_EditPhotoFakeLLM())

    src_b64 = base64.b64encode(big_buf.getvalue()).decode("ascii")
    # Turn 1 attaches image; Turn 2 asks to edit it without re-attaching
    events = list(
        agent.stream_chat(
            session_id="edit-s1",
            message="Make this a LinkedIn headshot with a navy blazer and office background",
            user_id="user-edit-1",
            images=[{"mime_type": "image/png", "data": src_b64}],
        )
    )
    file_evts = [e for e in events if e["type"] == "file"]
    done_evt = [e for e in events if e["type"] == "done"][-1]
    assert len(seen_calls) == 1
    assert "flux-2-klein-4b" in seen_calls[0]["url"]
    assert "input_image_0" in seen_calls[0]["files"]
    assert len(file_evts) == 1
    assert file_evts[0]["file"]["filename"] == "linkedin_headshot.jpg"
    assert f"/api/files/{file_evts[0]['file']['file_id']}" in done_evt["reply"]
    assert agent.files.get_daily_image_quota("user-edit-1", 20)["used"] == 1

    # Verify follow-up turn without new images still finds the previous HumanMessage's image
    from app.agent import _extract_latest_images
    snap = agent._graph.get_state({"configurable": {"thread_id": "edit-s1"}})
    recovered = _extract_latest_images(list(snap.values["messages"]))
    assert len(recovered) == 1
    assert recovered[0]["mime_type"] == "image/png"

    # Verify get_history preserves attached user images AND recovers generated file tags from ToolMessage
    hist = agent.get_history("edit-s1")
    assert len(hist) == 2
    assert hist[0]["role"] == "user"
    assert len(hist[0].get("images", [])) == 1
    assert hist[0]["images"][0].startswith("data:image/png;base64,")
    assert f"/api/files/{file_evts[0]['file']['file_id']}" in hist[1]["content"]

    agent.close()


def test_settings_shares_list_and_apps_status(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Owner", "email": "owner_s@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "owner_s@example.com", "password": "Password123"},
        ).status_code == 200

        chat = client.post("/api/chat", json={"message": "Hello Surya"}).json()
        sid = chat["session_id"]
        share = client.post(f"/api/sessions/{sid}/share").json()

        shares_resp = client.get("/api/shares")
        assert shares_resp.status_code == 200
        shares = shares_resp.json()["shares"]
        assert len(shares) == 1
        assert shares[0]["share_id"] == share["share_id"]
        assert shares[0]["share_url"] == share["share_url"]

        apps_resp = client.get("/api/apps/status")
        assert apps_resp.status_code == 200
        ids = {a["id"] for a in apps_resp.json()["apps"]}
        assert {"chat", "docs", "pdf", "image_gen", "web", "python", "memory"}.issubset(ids)

        # User B must not see User A's public links
        with TestClient(app) as other:
            assert other.post(
                "/api/auth/signup",
                json={"name": "Other", "email": "other_s@example.com", "password": "Password123"},
            ).status_code == 201
            assert other.post(
                "/api/auth/login",
                json={"email": "other_s@example.com", "password": "Password123"},
            ).status_code == 200
            assert other.get("/api/shares").json()["shares"] == []

        assert client.delete(f"/api/sessions/{sid}/share").status_code == 200
        assert client.get("/api/shares").json()["shares"] == []

    users.close()
    agent.close()


def test_specialized_surya_modes_in_chat_endpoint(tmp_path: Path) -> None:
    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Mode User", "email": "modes@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "modes@example.com", "password": "Password123"},
        ).status_code == 200

        r_img = client.post("/api/chat", json={"message": "A mountain sunrise", "mode": "image"})
        assert r_img.status_code == 200
        assert "Surya Image Studio" in r_img.json()["reply"]

        r_dr = client.post("/api/chat", json={"message": "Research quantum computing 2026", "mode": "deep_research"})
        assert r_dr.status_code == 200
        assert "Surya Deep Research" in r_dr.json()["reply"]

        r_pdf = client.post("/api/chat", json={"message": "Build a resume PDF", "mode": "pdf"})
        assert r_pdf.status_code == 200
        assert "Surya PDF Builder" in r_pdf.json()["reply"]

        r_lrn = client.post("/api/chat", json={"message": "Teach me recursion", "mode": "learning"})
        assert r_lrn.status_code == 200
        assert "Surya Guided Learning" in r_lrn.json()["reply"]

        # Unknown mode falls back cleanly to standard chat
        r_unk = client.post("/api/chat", json={"message": "Hi", "mode": "unknown_mode"})
        assert r_unk.status_code == 200
        assert "ACTIVE MODE:" not in r_unk.json()["reply"]

    users.close()
    agent.close()


def test_pin_chats_gems_canvas_compare_ocr_tiers_smart_titles_and_analytics(tmp_path: Path, monkeypatch) -> None:
    from pypdf import PdfReader
    from app.agent import _make_smart_title
    from app.tools import compare_my_documents

    # 1. Smart chat title generation
    assert _make_smart_title("Can you please explain quantum entanglement?") == "Explain quantum entanglement"
    assert _make_smart_title("ignored", topic="RAG Design") == "RAG Design"

    # 2. OCR mock for uploaded image doc in RAG
    monkeypatch.setattr("app.rag._ocr_image_bytes", lambda _b, _m, api_key, model="gemini-3.5-flash-lite": "OCR-SECRET-88")

    settings = make_test_settings(tmp_path, admin_email="boss2@example.com")
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path, admin_email=settings.admin_email)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Boss2", "email": "boss2@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "boss2@example.com", "password": "Password123"},
        ).status_code == 200
        me = client.get("/api/auth/me").json()["user"]

        # 3. Free tier has 500 messages / 20 images/day; paid tiers are unlimited (0)
        plans = client.get("/api/billing/plans").json()["models"]
        limits = {m["model_id"]: m["daily_image_limit"] for m in plans}
        assert limits == {"surya-mini": 20, "surya-core": 0, "surya-ultra": 0}
        msg_limits = {m["model_id"]: m["message_limit"] for m in plans}
        assert msg_limits["surya-core"] == 0
        assert msg_limits["surya-ultra"] == 0

        # 4. Pin / Unpin chats keeps pinned chat at top of list
        c1 = client.post("/api/chat", json={"message": "Can you write a poem?", "mode": "learning"}).json()
        c2 = client.post("/api/chat", json={"message": "Second regular chat"}).json()
        assert client.patch(f"/api/sessions/{c1['session_id']}/pin", json={"pinned": True}).status_code == 200
        sessions = client.get("/api/sessions").json()["sessions"]
        assert sessions[0]["session_id"] == c1["session_id"]
        assert sessions[0]["is_pinned"] == 1
        assert sessions[0]["title"] == "Write a poem"

        # 5. Custom Surya Agents (Gems) CRUD + instruction/default_mode injection + isolation
        gem = client.post(
            "/api/gems",
            json={
                "name": "Resume Architect",
                "description": "ATS resume optimizer",
                "instructions": "Always respond with ATS-friendly bullet points.",
                "default_mode": "pdf",
            },
        )
        assert gem.status_code == 201
        gem_id = gem.json()["gem"]["gem_id"]
        assert len(client.get("/api/gems").json()["gems"]) == 1
        gem_reply = client.post(
            "/api/chat",
            json={"message": "Review my resume", "gem_id": gem_id},
        )
        assert gem_reply.status_code == 200
        assert "ATS-friendly bullet points" in gem_reply.json()["reply"]
        assert "Surya PDF Builder" in gem_reply.json()["reply"]

        # 6. Canvas export to PDF
        canvas_pdf = client.post(
            "/api/canvas/export-pdf",
            json={
                "title": "Canvas Notes",
                "filename": "canvas_notes.pdf",
                "content": "# Heading\n\nExported straight from **Surya Canvas**.",
            },
        )
        assert canvas_pdf.status_code == 201
        fid = canvas_pdf.json()["file"]["file_id"]
        dl = client.get(f"/api/files/{fid}")
        assert dl.status_code == 200
        assert "Canvas Notes" in "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(dl.content)).pages)

        # 7. Upload PNG image via OCR into Knowledge Docs + multi-file compare tool
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (24, 24), color=(255, 255, 255)).save(buf, format="PNG")
        up_img = client.post(
            "/api/documents",
            files={"file": ("scan.png", buf.getvalue(), "image/png")},
        )
        assert up_img.status_code == 201
        assert agent.documents.search(me["user_id"], "OCR-SECRET-88")[0]["filename"] == "scan.png"

        client.post(
            "/api/documents",
            files={"file": ("notes_b.txt", b"Second file compares revenue 2026 growth.", "text/plain")},
        )
        t_uid = active_user_id.set(me["user_id"])
        t_doc = active_doc_store.set(agent.documents)
        try:
            cmp_out = compare_my_documents.invoke({"filenames": "scan.png,notes_b.txt", "focus": "revenue"})
            assert "scan.png" in cmp_out
            assert "notes_b.txt" in cmp_out
            assert "OCR-SECRET-88" in cmp_out
        finally:
            active_doc_store.reset(t_doc)
            active_user_id.reset(t_uid)

        # 8. Admin Analytics endpoint returns 14-day series + mode breakdown
        analytics = client.get("/api/admin/analytics")
        assert analytics.status_code == 200
        adata = analytics.json()
        assert len(adata["days"]) == 14
        assert adata["totals"]["messages_14d"] >= 3
        assert adata["modes"].get("learning", 0) >= 1

        # Cleanup Gem isolation check
        assert client.delete(f"/api/gems/{gem_id}").status_code == 200
        assert client.get("/api/gems").json()["gems"] == []

    billing.close()
    users.close()
    agent.close()


def test_security_hardening_ssrf_sandbox_lockout_revocation_headers_and_audit(tmp_path: Path, monkeypatch) -> None:
    # 1. Sandboxed Python runner blocks dangerous imports/calls while allowing safe math
    assert "Execution blocked" in run_python_code.invoke({"code": "import os\nprint(os.environ)"})
    assert "Execution blocked" in run_python_code.invoke({"code": "print(open('.env').read())"})
    assert "Execution blocked" in run_python_code.invoke({"code": "import subprocess"})
    assert "6" in run_python_code.invoke({"code": "print(sum([1, 2, 3]))"})

    # 2. SSRF redirect bypass blocked
    class _RedirectResp:
        status_code = 302
        headers = {"Location": "http://127.0.0.1:8000/api/health"}
        text = ""

    monkeypatch.setattr("app.tools._is_public_http_url", lambda u: "example.com" in u)
    monkeypatch.setattr("app.tools.httpx.Client.get", lambda _s, _u, **_k: _RedirectResp())
    assert "Blocked redirect" in fetch_webpage.invoke({"url": "https://example.com/redir"})

    # 3. Security headers (CSP, Permissions-Policy, HSTS when cookie_secure=True)
    base = make_test_settings(tmp_path, admin_email="secadmin@example.com")
    settings = Settings(**{**base.__dict__, "cookie_secure": True})
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path, admin_email=settings.admin_email)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert "Content-Security-Policy" in h.headers
        assert "Permissions-Policy" in h.headers
        assert "Strict-Transport-Security" in h.headers

        # 4. Signup + admin login + audit logs
        assert client.post(
            "/api/auth/signup",
            json={"name": "Sec Admin", "email": "secadmin@example.com", "password": "Password123"},
        ).status_code == 201
        login_res = client.post(
            "/api/auth/login",
            json={"email": "secadmin@example.com", "password": "Password123"},
        )
        assert login_res.status_code == 200
        old_token = login_res.json()["access_token"]
        auth_h = {"Authorization": f"Bearer {old_token}"}
        me = client.get("/api/auth/me", headers=auth_h).json()["user"]

        # 5. Magic-byte upload validation rejects spoofed PDF / PNG
        fake_pdf = client.post(
            "/api/documents",
            files={"file": ("evil.pdf", b"not a real pdf", "application/pdf")},
            headers=auth_h,
        )
        assert fake_pdf.status_code == 400
        assert "PDF header" in fake_pdf.json()["detail"]

        fake_png = client.post(
            "/api/documents",
            files={"file": ("evil.png", b"not a real png", "image/png")},
            headers=auth_h,
        )
        assert fake_png.status_code == 400
        assert "PNG" in fake_png.json()["detail"]

        # 6. Export my data works
        exp = client.get("/api/auth/export-data", headers=auth_h)
        assert exp.status_code == 200
        assert exp.json()["user"]["email"] == "secadmin@example.com"

        # 7. Admin action recorded in audit log
        grant = client.post(
            f"/api/admin/users/{me['user_id']}/plan",
            json={"plan_id": "surya-core"},
            headers=auth_h,
        )
        assert grant.status_code == 200
        audit = client.get("/api/admin/audit", headers=auth_h)
        assert audit.status_code == 200
        assert any(row["action"] == "plan_grant" for row in audit.json()["logs"])

        # 8. Log out all devices revokes previously issued tokens immediately
        assert client.post("/api/auth/logout-all", headers=auth_h).status_code == 200
        assert client.get("/api/auth/me", headers=auth_h).status_code == 401

        # 9. Brute-force account lockout after 5 consecutive failed attempts (HTTP 423)
        assert client.post(
            "/api/auth/signup",
            json={"name": "Victim", "email": "victim@example.com", "password": "Password123"},
        ).status_code == 201
        for _ in range(4):
            assert client.post(
                "/api/auth/login",
                json={"email": "victim@example.com", "password": "WrongPassword!"},
            ).status_code == 401
        locked = client.post(
            "/api/auth/login",
            json={"email": "victim@example.com", "password": "WrongPassword!"},
        )
        assert locked.status_code == 423
        still_locked = client.post(
            "/api/auth/login",
            json={"email": "victim@example.com", "password": "Password123"},
        )
        assert still_locked.status_code == 423

    billing.close()
    users.close()
    agent.close()


def test_new_13_features_end_to_end(tmp_path: Path) -> None:
    from app.config import build_system_prompt
    from app.email_service import send_payment_receipt_email

    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    # Multi-language system prompt instruction
    hi_prompt = build_system_prompt(language="hi")
    assert "Hindi" in hi_prompt

    # Payment receipt email returns False cleanly when SMTP is not configured
    assert send_payment_receipt_email(
        settings=settings,
        to_email="buyer@example.com",
        plan_name="Surya Core",
        amount_inr=499,
        order_id="order_test_1",
        payment_id="pay_test_1",
    ) is False

    with TestClient(app) as client:
        # 1. PWA manifest & service worker
        mf = client.get("/manifest.json")
        assert mf.status_code == 200
        assert mf.json()["name"] == "Surya AI"
        sw = client.get("/sw.js")
        assert sw.status_code == 200
        assert "serviceWorker" in sw.text or "addEventListener" in sw.text

        # Auth signup & login
        assert client.post(
            "/api/auth/signup",
            json={"name": "Feat User", "email": "feat@example.com", "password": "Password123"},
        ).status_code == 201
        login = client.post(
            "/api/auth/login",
            json={"email": "feat@example.com", "password": "Password123"},
        )
        assert login.status_code == 200
        auth_h = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # 2. Multi-format Canvas exports: PDF, DOCX, HTML
        pdf_res = client.post(
            "/api/canvas/export",
            json={"title": "My Report", "content": "# Hello\n\nWorld **bold**.", "format": "pdf"},
            headers=auth_h,
        )
        assert pdf_res.status_code == 201
        pdf_id = pdf_res.json()["file"]["file_id"]
        pdf_bytes = client.get(f"/api/files/{pdf_id}", headers=auth_h).content
        assert pdf_bytes.startswith(b"%PDF")

        docx_res = client.post(
            "/api/canvas/export",
            json={"title": "My Doc", "content": "# Heading\n\n- Bullet one", "format": "docx"},
            headers=auth_h,
        )
        assert docx_res.status_code == 201
        docx_id = docx_res.json()["file"]["file_id"]
        docx_bytes = client.get(f"/api/files/{docx_id}", headers=auth_h).content
        assert docx_bytes[:2] == b"PK"
        with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as zf:
            assert "word/document.xml" in zf.namelist()
            doc_xml = zf.read("word/document.xml").decode("utf-8")
            assert "My Doc" in doc_xml
            assert "Bullet one" in doc_xml

        html_res = client.post(
            "/api/canvas/export",
            json={"title": "My Page", "content": "# Welcome\n\nStandalone HTML.", "format": "html"},
            headers=auth_h,
        )
        assert html_res.status_code == 201
        html_id = html_res.json()["file"]["file_id"]
        html_bytes = client.get(f"/api/files/{html_id}", headers=auth_h).content
        assert b"<!doctype html>" in html_bytes.lower()
        assert b"My Page" in html_bytes

        # 3. Projects (Folders) + session assignment & filtering
        p_create = client.post("/api/projects", json={"name": "Work Research"}, headers=auth_h)
        assert p_create.status_code == 201
        project_id = p_create.json()["project"]["project_id"]

        p_list = client.get("/api/projects", headers=auth_h)
        assert p_list.status_code == 200
        assert any(p["project_id"] == project_id for p in p_list.json()["projects"])

        chat_res = client.post(
            "/api/chat",
            json={"message": "Hello in Hindi", "language": "hi"},
            headers=auth_h,
        )
        assert chat_res.status_code == 200
        sid = chat_res.json()["session_id"]

        assign = client.patch(
            f"/api/sessions/{sid}/project",
            json={"project_id": project_id},
            headers=auth_h,
        )
        assert assign.status_code == 200

        filtered = client.get(f"/api/sessions?project_id={project_id}", headers=auth_h)
        assert filtered.status_code == 200
        assert [s["session_id"] for s in filtered.json()["sessions"]] == [sid]

        assert client.delete(f"/api/projects/{project_id}", headers=auth_h).status_code == 200

        # 4. Reminders / Daily Study Goals CRUD
        r_create = client.post(
            "/api/reminders",
            json={"title": "Revise SQL joins", "due_at": "20:00"},
            headers=auth_h,
        )
        assert r_create.status_code == 201
        rid = r_create.json()["reminder"]["reminder_id"]

        r_list = client.get("/api/reminders", headers=auth_h)
        assert r_list.status_code == 200
        assert any(r["reminder_id"] == rid for r in r_list.json()["reminders"])

        r_patch = client.patch(f"/api/reminders/{rid}", json={"done": True}, headers=auth_h)
        assert r_patch.status_code == 200
        assert r_patch.json()["done"] is True

        assert client.delete(f"/api/reminders/{rid}", headers=auth_h).status_code == 200

        # 5. Self-service Delete Account
        del_res = client.delete("/api/auth/account", headers=auth_h)
        assert del_res.status_code == 200
        assert client.get("/api/auth/me", headers=auth_h).status_code == 401

    users.close()
    agent.close()


def test_csrf_protection_and_totp_2fa(tmp_path: Path) -> None:
    from app.totp import compute_totp

    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    app = create_app(custom_agent=agent, custom_settings=settings, custom_user_store=users)

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "TwoFA Admin", "email": "2fa@example.com", "password": "Password123"},
        ).status_code == 201
        login = client.post(
            "/api/auth/login",
            json={"email": "2fa@example.com", "password": "Password123"},
        )
        assert login.status_code == 200
        csrf_token = login.json()["csrf_token"]
        assert csrf_token

        # 1. Cookie-authenticated mutation WITHOUT X-CSRF-Token is blocked with 403
        blocked = client.post(
            "/api/projects",
            json={"name": "Evil CSRF Project"},
            headers={"X-CSRF-Token": ""},
        )
        assert blocked.status_code == 403
        assert "CSRF" in blocked.json()["detail"]

        # 2. Cookie-authenticated mutation WITH matching X-CSRF-Token succeeds
        csrf_h = {"X-CSRF-Token": csrf_token}
        ok_proj = client.post("/api/projects", json={"name": "Safe Project"}, headers=csrf_h)
        assert ok_proj.status_code == 201

        # 3. 2FA setup -> enable with wrong code fails -> enable with valid code succeeds
        setup = client.post("/api/auth/2fa/setup", headers=csrf_h)
        assert setup.status_code == 200
        secret = setup.json()["secret"]
        assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")

        bad_en = client.post("/api/auth/2fa/enable", json={"code": "000000"}, headers=csrf_h)
        assert bad_en.status_code == 400

        valid_code = compute_totp(secret)
        good_en = client.post("/api/auth/2fa/enable", json={"code": valid_code}, headers=csrf_h)
        assert good_en.status_code == 200
        assert client.get("/api/auth/2fa/status").json()["totp_enabled"] is True

        # 4. Login without TOTP code returns 403 TOTP_REQUIRED; wrong code returns 401; valid succeeds
        no_code = client.post(
            "/api/auth/login",
            json={"email": "2fa@example.com", "password": "Password123"},
        )
        assert no_code.status_code == 403
        assert no_code.json()["code"] == "TOTP_REQUIRED"

        wrong_code = client.post(
            "/api/auth/login",
            json={"email": "2fa@example.com", "password": "Password123", "totp_code": "000000"},
        )
        assert wrong_code.status_code == 401

        ok_2fa = client.post(
            "/api/auth/login",
            json={"email": "2fa@example.com", "password": "Password123", "totp_code": compute_totp(secret)},
        )
        assert ok_2fa.status_code == 200
        csrf_h2 = {"X-CSRF-Token": ok_2fa.json()["csrf_token"]}

        # 5. Disable 2FA with account password works
        dis = client.post("/api/auth/2fa/disable", json={"password": "Password123"}, headers=csrf_h2)
        assert dis.status_code == 200
        assert client.get("/api/auth/2fa/status").json()["totp_enabled"] is False

    users.close()
    agent.close()


def test_detailed_pdf_invoice_generation_and_isolation(tmp_path: Path) -> None:
    from pypdf import PdfReader

    settings = make_test_settings(tmp_path)
    agent = ProjectAgent(settings=settings, llm=FakeChatModel())
    users = UserStore(settings.db_path)
    billing = BillingStore(settings)
    app = create_app(
        custom_agent=agent,
        custom_settings=settings,
        custom_user_store=users,
        custom_billing_store=billing,
    )

    with TestClient(app) as client:
        assert client.post(
            "/api/auth/signup",
            json={"name": "Buyer One", "email": "buyer1@example.com", "password": "Password123"},
        ).status_code == 201
        assert client.post(
            "/api/auth/login",
            json={"email": "buyer1@example.com", "password": "Password123"},
        ).status_code == 200
        buyer = client.get("/api/auth/me").json()["user"]

        # Record a paid order directly
        billing.db.execute(
            """
            INSERT INTO payment_orders (order_id, user_id, plan_id, amount_paise, currency, mode, status, payment_id, created_at, paid_at)
            VALUES (?, ?, ?, ?, 'INR', 'razorpay', 'paid', ?, '2026-12-22T06:00:00+00:00', '2026-12-22T06:01:00+00:00')
            """,
            ("order_TESTINV99", buyer["user_id"], "surya-core", 29900, "pay_LIVE12345"),
            commit=True,
        )

        # User sees their invoice in /api/billing/orders
        orders = client.get("/api/billing/orders").json()["orders"]
        assert len(orders) == 1
        assert orders[0]["invoice_no"] == "INV-SURYA-ESTINV99"
        assert orders[0]["amount_inr"] == 299

        # Downloading returns a valid PDF with full itemized billing details
        inv_res = client.get(orders[0]["invoice_url"])
        assert inv_res.status_code == 200
        assert inv_res.headers["content-type"] == "application/pdf"
        assert "attachment" in inv_res.headers["content-disposition"]
        assert inv_res.content.startswith(b"%PDF")

        text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(inv_res.content)).pages)
        assert "SURYA AI" in text
        assert "INV-SURYA-ESTINV99" in text
        assert "buyer1@example.com" in text
        assert "Surya Core" in text
        assert "order_TESTINV99" in text
        assert "pay_LIVE12345" in text
        assert "299.00" in text

        # Another user cannot view or download Buyer One's invoice (403)
        with TestClient(app) as other:
            assert other.post(
                "/api/auth/signup",
                json={"name": "Other User", "email": "otherinv@example.com", "password": "Password123"},
            ).status_code == 201
            assert other.post(
                "/api/auth/login",
                json={"email": "otherinv@example.com", "password": "Password123"},
            ).status_code == 200
            assert other.get("/api/billing/orders").json()["orders"] == []
            assert other.get("/api/billing/orders/order_TESTINV99/invoice").status_code == 403

    billing.close()
    users.close()
    agent.close()
