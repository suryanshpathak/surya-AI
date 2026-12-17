# Surya AI — Modular Documentation Index

**Surya AI** is a full-stack conversational AI platform with Sign Up/Log In authentication, original multi-tier Surya models (`Surya Mini`, `Surya Core`, `Surya Ultra`), long-time usage restrictions, Razorpay Checkout upgrades, SSE streaming, private PDF/DOCX/XLSX RAG, web search, custom tools, and PostgreSQL/SQLite memory.

**Live App:** [https://surya-ai-70d7.onrender.com](https://surya-ai-70d7.onrender.com)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/suryanshpathak/surya-AI)

> Every topic and every project role has its own separate `README.md` file below.

---

## Topic-by-Topic Guides

| Step | Topic | Separate README |
| :--- | :--- | :--- |
| **01** | Setup, Virtual Environment & API Key | [docs/01-setup-and-environment/README.md](docs/01-setup-and-environment/README.md) |
| **02** | Model Prompts & Topic Continuity | [docs/02-llm-and-topic-prompts/README.md](docs/02-llm-and-topic-prompts/README.md) |
| **03** | Persistent SQLite Chat Memory | [docs/03-persistent-memory/README.md](docs/03-persistent-memory/README.md) |
| **04** | Custom Tools & LangGraph Agent Loop | [docs/04-custom-tools-and-agent/README.md](docs/04-custom-tools-and-agent/README.md) |
| **05** | FastAPI Backend & Surya AI Web UI | [docs/05-api-and-web-ui/README.md](docs/05-api-and-web-ui/README.md) |
| **06** | External Project Integration & Testing | [docs/06-project-integration/README.md](docs/06-project-integration/README.md) |
| **07** | Authentication, Security & User Isolation | [docs/07-authentication-and-security/README.md](docs/07-authentication-and-security/README.md) |
| **08** | Streaming, RAG, Web Search & Observability | [docs/08-rag-streaming-and-advanced-tools/README.md](docs/08-rag-streaming-and-advanced-tools/README.md) |
| **09** | Original Surya AI Models & Usage Restrictions | [docs/09-surya-models-and-tiers/README.md](docs/09-surya-models-and-tiers/README.md) |
| **10** | Razorpay Payments & Plan Upgrades | [docs/10-razorpay-payments-and-subscriptions/README.md](docs/10-razorpay-payments-and-subscriptions/README.md) |
| **11** | Production Deployment, SMTP & Compliance | [docs/11-production-deployment-and-compliance/README.md](docs/11-production-deployment-and-compliance/README.md) |

---

## Project Roles (Separate README per Role)

| Role | Scope | Separate README |
| :--- | :--- | :--- |
| **Administrator** | User overview, revenue, manual plan & role controls | [docs/roles/admin/README.md](docs/roles/admin/README.md) |
| **Free Subscriber** | `Surya Mini`, 15-message cap, upgrade flow | [docs/roles/free-subscriber/README.md](docs/roles/free-subscriber/README.md) |
| **Plus & Pro Subscriber** | `Surya Core` / `Surya Ultra`, vision, higher limits | [docs/roles/paid-subscriber/README.md](docs/roles/paid-subscriber/README.md) |
| **Auth & Security Guard** | Sign up, login, `scrypt`, tokens, rate limits | [docs/roles/auth-and-security-guard/README.md](docs/roles/auth-and-security-guard/README.md) |
| **AI Agent & Tool Executor** | LangGraph loop, streaming, isolated tools | [docs/roles/ai-agent-and-tools/README.md](docs/roles/ai-agent-and-tools/README.md) |
| **Memory & RAG Curator** | Checkpoints, cross-chat memory, PDF/text RAG | [docs/roles/memory-and-rag-curator/README.md](docs/roles/memory-and-rag-curator/README.md) |
| **Billing & Razorpay Controller** | Model tiers, quotas, Razorpay orders & HMAC verify | [docs/roles/billing-and-razorpay-controller/README.md](docs/roles/billing-and-razorpay-controller/README.md) |
| **API Gateway & Web Client** | FastAPI routes, SSE, Surya AI chat UI | [docs/roles/api-and-ui-gateway/README.md](docs/roles/api-and-ui-gateway/README.md) |

---

## Quick Launch

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.server:app --reload
```

Open **http://127.0.0.1:8000**, **Sign Up**, then **Log In** to use **Surya AI**.
