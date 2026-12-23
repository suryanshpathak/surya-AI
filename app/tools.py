import ast
import base64
import contextvars
import ipaddress
import operator
import re
import socket
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from langchain_core.tools import tool
from app.config import NOTES_DIR
from app.generators import build_pdf_bytes, edit_image_bytes, generate_image_bytes

# Request-scoped execution context so tools isolate data per logged-in user.
active_user_id: contextvars.ContextVar[str] = contextvars.ContextVar("active_user_id", default="shared")
active_doc_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_doc_store", default=None)
active_memory_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_memory_store", default=None)
active_note_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_note_store", default=None)
active_file_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_file_store", default=None)
active_generated_files: contextvars.ContextVar[list[dict] | None] = contextvars.ContextVar(
    "active_generated_files", default=None
)
active_api_key: contextvars.ContextVar[str] = contextvars.ContextVar("active_api_key", default="")
active_image_model: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_image_model", default="gemini-3.1-flash-lite-image"
)
active_daily_image_limit: contextvars.ContextVar[int] = contextvars.ContextVar(
    "active_daily_image_limit", default=20
)
active_cf_account_id: contextvars.ContextVar[str] = contextvars.ContextVar("active_cf_account_id", default="")
active_cf_api_token: contextvars.ContextVar[str] = contextvars.ContextVar("active_cf_api_token", default="")
active_cf_image_model: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_cf_image_model", default="@cf/black-forest-labs/flux-1-schnell"
)
active_cf_image_edit_model: contextvars.ContextVar[str] = contextvars.ContextVar(
    "active_cf_image_edit_model", default="@cf/black-forest-labs/flux-2-klein-4b"
)
active_input_images: contextvars.ContextVar[list[dict[str, str]] | None] = contextvars.ContextVar(
    "active_input_images", default=None
)

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _eval_ast(node: ast.AST) -> float | int:
    if isinstance(node, ast.Expression):
        return _eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval_ast(node.left), _eval_ast(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
        return _SAFE_OPS[type(node.op)](_eval_ast(node.operand))
    raise ValueError("Unsupported mathematical expression.")


def _user_notes_dir() -> Path:
    uid = re.sub(r"[^a-zA-Z0-9_-]+", "_", active_user_id.get() or "shared")
    folder = NOTES_DIR / uid
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _note_path(title: str) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", title.strip()).strip("_").lower()
    if not slug:
        raise ValueError("Note title must contain letters or numbers.")
    return _user_notes_dir() / f"{slug}.txt"


def _is_public_http_url(url: str) -> bool:
    """Reject non-HTTP(S) URLs and private/loopback/link-local addresses to prevent SSRF."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"}:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except OSError:
        return False
    return True


@tool
def get_current_datetime() -> str:
    """Return the current local date and time."""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@tool
def calculate(expression: str) -> str:
    """Safely evaluate a basic arithmetic expression (e.g. '12 * (4 + 3)')."""
    try:
        parsed = ast.parse(expression, mode="eval")
        return str(_eval_ast(parsed))
    except Exception as exc:
        return f"Calculation error: {exc}"


@tool
def save_note(title: str, content: str) -> str:
    """Save a private project note by title for the current user."""
    try:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", title.strip()).strip("_").lower()
        if not slug:
            raise ValueError("Note title must contain letters or numbers.")
        store = active_note_store.get()
        if store is not None:
            store.save_note(active_user_id.get() or "shared", slug, content.strip())
            return f"Saved note '{slug}'."
        path = _note_path(title)
        path.write_text(content.strip(), encoding="utf-8")
        return f"Saved note '{path.stem}'."
    except Exception as exc:
        return f"Could not save note: {exc}"


@tool
def read_note(title: str) -> str:
    """Read a previously saved private project note by title."""
    try:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", title.strip()).strip("_").lower()
        if not slug:
            raise ValueError("Note title must contain letters or numbers.")
        store = active_note_store.get()
        if store is not None:
            text = store.read_note(active_user_id.get() or "shared", slug)
            return text if text is not None else f"No note found with title '{slug}'."
        path = _note_path(title)
        if not path.exists():
            return f"No note found with title '{path.stem}'."
        return path.read_text(encoding="utf-8")
    except Exception as exc:
        return f"Could not read note: {exc}"


@tool
def list_notes() -> str:
    """List all saved project note titles for the current user."""
    store = active_note_store.get()
    if store is not None:
        titles = store.list_notes(active_user_id.get() or "shared")
        return ", ".join(titles) if titles else "No notes saved yet."
    titles = sorted(p.stem for p in _user_notes_dir().glob("*.txt"))
    return ", ".join(titles) if titles else "No notes saved yet."


@tool
def list_my_documents() -> str:
    """List all documents uploaded by the current user (filename, chunks, and character count)."""
    store = active_doc_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Document knowledge base is not available."
    docs = store.list_documents(uid)
    if not docs:
        return "No documents have been uploaded by this user yet."
    lines = [
        f"- {d['filename']} ({d['chunk_count']} chunk(s), {d['char_count']} chars)"
        for d in docs
    ]
    return "Uploaded documents:\n" + "\n".join(lines)


@tool
def read_my_document(filename: str = "", start_chunk: int = 1, max_chunks: int = 6) -> str:
    """Read sequential chunks from one of the user's uploaded documents (defaults to the latest upload)."""
    store = active_doc_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Document knowledge base is not available."
    docs = store.list_documents(uid)
    if not docs:
        return "No documents have been uploaded by this user yet."
    zero_based_start = max(0, int(start_chunk) - 1)
    chunks = store.get_document_chunks(
        user_id=uid,
        filename=filename,
        start_chunk=zero_based_start,
        limit=max_chunks,
    )
    if not chunks:
        available = ", ".join(d["filename"] for d in docs)
        return f"Could not find matching document chunks. Available uploaded documents: {available}"
    formatted = [
        f"[{c['filename']} | chunk {c['chunk_index'] + 1}]\n{c['content']}"
        for c in chunks
    ]
    return "\n\n---\n\n".join(formatted)


@tool
def search_my_documents(query: str) -> str:
    """Search the current user's uploaded PDF, DOCX, XLSX, and text documents for relevant passages."""
    store = active_doc_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Document knowledge base is not available."
    docs = store.list_documents(uid)
    if not docs:
        return "No documents have been uploaded by this user yet."
    matches = store.search(user_id=uid, query=query, top_k=5)
    if matches:
        formatted = [
            f"[{m['filename']} | chunk {m['chunk_index'] + 1}]\n{m['content']}"
            for m in matches
        ]
        return "\n\n---\n\n".join(formatted)

    # Generic queries (e.g. "summarize my document") may not match BM25 keywords.
    # Return the uploaded document inventory plus opening chunks so the assistant never
    # falsely tells the user they haven't uploaded any file.
    doc_list = ", ".join(f"{d['filename']} ({d['chunk_count']} chunk(s))" for d in docs)
    preview_chunks = store.get_document_chunks(user_id=uid, filename="", start_chunk=0, limit=4)
    if not preview_chunks:
        return f"Uploaded documents exist ({doc_list}), but no text chunks were found."
    formatted = [
        f"[{c['filename']} | chunk {c['chunk_index'] + 1}]\n{c['content']}"
        for c in preview_chunks
    ]
    return (
        f"Uploaded documents available: {doc_list}.\n"
        f"No exact keyword hit for '{query}', so here are the opening chunks from the latest document "
        f"(call read_my_document with filename/start_chunk if you need more):\n\n"
        + "\n\n---\n\n".join(formatted)
    )


@tool
def remember_user_fact(fact: str) -> str:
    """Save an important fact or preference about the user to remember across all future chats."""
    store = active_memory_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Long-term user memory is not available."
    try:
        saved = store.add_memory(user_id=uid, fact=fact)
        return f"Remembered for future chats: {saved['fact']}"
    except Exception as exc:
        return f"Could not save memory: {exc}"


def _ddgs_search(query: str, max_results: int = 6) -> list[dict]:
    backends = ("auto", "html", "lite")
    last_exc: Exception | None = None
    for backend in backends:
        try:
            with DDGS(timeout=12) as ddgs:
                results = list(ddgs.text(query, max_results=max_results, backend=backend))
            if results:
                return results
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise last_exc
    return []


def _wikipedia_fallback_search(query: str, max_results: int = 5) -> list[dict]:
    with httpx.Client(timeout=10.0) as client:
        resp = client.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": max_results,
                "format": "json",
                "utf8": 1,
            },
            headers={"User-Agent": "SuryaAI/1.0 (DeepResearch)"},
        )
        resp.raise_for_status()
        items = (resp.json().get("query") or {}).get("search") or []
    out: list[dict] = []
    for it in items:
        title = it.get("title", "Untitled")
        snippet = BeautifulSoup(it.get("snippet", ""), "html.parser").get_text(" ", strip=True)
        slug = title.replace(" ", "_")
        out.append(
            {
                "title": f"{title} (Wikipedia)",
                "href": f"https://en.wikipedia.org/wiki/{slug}",
                "body": snippet,
            }
        )
    return out


@tool
def web_search(query: str) -> str:
    """Search the live web for recent information, news, documentation, or facts."""
    results: list[dict] = []
    errors: list[str] = []
    try:
        results = _ddgs_search(query, max_results=6)
    except Exception as exc:
        errors.append(f"ddgs: {exc}")

    if not results:
        try:
            results = _wikipedia_fallback_search(query, max_results=5)
        except Exception as exc:
            errors.append(f"wikipedia: {exc}")

    if not results:
        if errors:
            return f"Web search error: {'; '.join(errors)}"
        return "No web search results found."

    lines = []
    for item in results:
        title = item.get("title", "Untitled")
        href = item.get("href", "")
        body = item.get("body", "")
        lines.append(f"- {title}\n  URL: {href}\n  {body}")
    return "\n".join(lines)


@tool
def fetch_webpage(url: str) -> str:
    """Fetch and extract readable text from a public http/https webpage URL."""
    current_url = (url or "").strip()
    if not _is_public_http_url(current_url):
        return "Blocked URL: only public http/https URLs are allowed."
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            resp = None
            for _ in range(4):
                resp = client.get(current_url, headers={"User-Agent": "SuryaAI/1.0"})
                if resp.status_code in {301, 302, 303, 307, 308}:
                    loc = resp.headers.get("Location", "").strip()
                    if not loc:
                        return "Blocked redirect: missing Location header."
                    next_url = urljoin(current_url, loc)
                    if not _is_public_http_url(next_url):
                        return "Blocked redirect: destination URL is not a public http/https address."
                    current_url = next_url
                    continue
                break
            if resp is None:
                return "Failed to fetch webpage: empty response."
            if resp.status_code in {301, 302, 303, 307, 308}:
                return "Blocked webpage: too many redirects."
            resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
        return text[:6000] if text else "Page returned no readable text."
    except Exception as exc:
        return f"Failed to fetch webpage: {exc}"


_BLOCKED_PY_MODULES = {
    "os",
    "subprocess",
    "socket",
    "shutil",
    "pathlib",
    "urllib",
    "httpx",
    "requests",
    "ctypes",
    "multiprocessing",
    "signal",
    "sqlite3",
    "psycopg",
    "dotenv",
    "importlib",
}
_BLOCKED_PY_CALLS = {"open", "eval", "exec", "__import__", "compile", "breakpoint"}


def _validate_python_snippet(code: str) -> str | None:
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return f"Syntax error: {exc}"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root in _BLOCKED_PY_MODULES:
                    return f"Blocked import '{root}' in sandboxed Python runner."
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root in _BLOCKED_PY_MODULES:
                return f"Blocked import '{root}' in sandboxed Python runner."
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _BLOCKED_PY_CALLS:
                return f"Blocked call '{node.func.id}()' in sandboxed Python runner."
            if isinstance(node.func, ast.Attribute) and node.func.attr in {"environ", "system", "popen"}:
                return f"Blocked attribute '{node.func.attr}' in sandboxed Python runner."
    return None


@tool
def run_python_code(code: str) -> str:
    """Run a short Python snippet in isolated mode (5s timeout) for calculations or data processing."""
    if len(code) > 4000:
        return "Code snippet too long (max 4000 characters)."
    blocked_reason = _validate_python_snippet(code)
    if blocked_reason:
        return f"Execution blocked: {blocked_reason}"
    try:
        with tempfile.TemporaryDirectory() as sandbox_dir:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", code],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=sandbox_dir,
                env={},
            )
        output = (proc.stdout or "") + (f"\nSTDERR:\n{proc.stderr}" if proc.stderr else "")
        output = output.strip() or "(completed with no printed output)"
        return output[:4000]
    except subprocess.TimeoutExpired:
        return "Execution timed out after 5 seconds."
    except Exception as exc:
        return f"Execution error: {exc}"


@tool
def generate_pdf(
    title: str,
    content: str,
    filename: str = "updated_document.pdf",
    subtitle: str = "",
    image_file_ids: list[str] | None = None,
) -> str:
    """Create a downloadable styled PDF from Markdown content (and optional generated image file_ids)."""
    store = active_file_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "PDF generation store is not available."
    try:
        embedded_images: list[tuple[str, bytes]] = []
        if image_file_ids:
            for fid in image_file_ids[:6]:
                rec = store.get_file(uid, str(fid).strip())
                if rec and str(rec.get("mime_type", "")).startswith("image/"):
                    embedded_images.append((rec["filename"], rec["content"]))

        pdf_bytes = build_pdf_bytes(
            title=title or "Updated Document",
            markdown_content=content,
            subtitle=subtitle,
            embedded_images=embedded_images or None,
        )
        saved = store.save_file(
            user_id=uid,
            filename=filename if filename.lower().endswith(".pdf") else f"{filename}.pdf",
            mime_type="application/pdf",
            content=pdf_bytes,
        )
        sink = active_generated_files.get()
        if sink is not None:
            sink.append(saved)
        kb = round(saved["size_bytes"] / 1024, 1)
        return (
            f"Generated PDF '{saved['filename']}' (file_id: {saved['file_id']}, {kb} KB).\n"
            f"Include this exact line in your reply so the direct Download button renders inside the chat (do not tell the user to go elsewhere):\n"
            f"[Download {saved['filename']}]({saved['url']})"
        )
    except Exception as exc:
        return f"PDF generation error: {exc}"


@tool
def generate_image(
    prompt: str,
    filename: str = "generated_image.png",
    aspect_ratio: str = "1:1",
) -> str:
    """Generate an AI image from a descriptive prompt (aspect_ratio: 1:1, 16:9, 9:16, 4:3, 3:4)."""
    store = active_file_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Image storage is not available."
    daily_limit = active_daily_image_limit.get()
    quota = store.get_daily_image_quota(uid, daily_limit=daily_limit)
    if quota["reached"]:
        return (
            f"Daily image generation quota reached ({quota['used']}/{quota['limit']} images generated today). "
            "Your quota resets daily at 00:00 UTC — please try again tomorrow."
        )
    try:
        img_bytes, mime_type = generate_image_bytes(
            prompt=prompt,
            api_key=active_api_key.get(),
            model=active_image_model.get(),
            aspect_ratio=aspect_ratio,
            cf_account_id=active_cf_account_id.get(),
            cf_api_token=active_cf_api_token.get(),
            cf_image_model=active_cf_image_model.get(),
        )
        saved = store.save_file(
            user_id=uid,
            filename=filename,
            mime_type=mime_type,
            content=img_bytes,
        )
        store.log_image_generation(uid, saved["filename"])
        updated = store.get_daily_image_quota(uid, daily_limit=daily_limit)
        sink = active_generated_files.get()
        if sink is not None:
            sink.append(saved)
        kb = round(saved["size_bytes"] / 1024, 1)
        q_note = (
            f"Daily image quota: {updated['used']} generated today (Unlimited plan)."
            if updated.get("unlimited")
            else f"Daily image quota: {updated['used']}/{updated['limit']} used ({updated['remaining']} remaining today)."
        )
        return (
            f"Generated image '{saved['filename']}' (file_id: {saved['file_id']}, {kb} KB). "
            f"{q_note}\n"
            f"Include this exact line in your reply so the image preview and direct Download button render inside the chat (do not tell the user to go elsewhere):\n"
            f"![{saved['filename']}]({saved['url']})"
        )
    except Exception as exc:
        return f"Image generation error: {exc}"


@tool
def edit_attached_image(
    prompt: str,
    filename: str = "edited_image.jpg",
    aspect_ratio: str = "1:1",
) -> str:
    """Edit or transform the user's most recently attached photo (e.g. change background, clothing, or style)."""
    store = active_file_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Image storage is not available."
    imgs = active_input_images.get() or []
    if not imgs:
        return "No attached photo found in this chat. Please attach/upload a photo first and ask again."

    daily_limit = active_daily_image_limit.get()
    quota = store.get_daily_image_quota(uid, daily_limit=daily_limit)
    if quota["reached"]:
        return (
            f"Daily image generation quota reached ({quota['used']}/{quota['limit']} images generated today). "
            "Your quota resets daily at 00:00 UTC — please try again tomorrow."
        )
    try:
        latest = imgs[-1]
        raw_b64 = latest.get("data", "")
        src_bytes = base64.b64decode(raw_b64)
        src_mime = latest.get("mime_type", "image/jpeg")

        out_bytes, mime_type = edit_image_bytes(
            prompt=prompt,
            source_image_bytes=src_bytes,
            source_mime_type=src_mime,
            api_key=active_api_key.get(),
            model=active_image_model.get(),
            aspect_ratio=aspect_ratio,
            cf_account_id=active_cf_account_id.get(),
            cf_api_token=active_cf_api_token.get(),
            cf_edit_model=active_cf_image_edit_model.get(),
        )
        saved = store.save_file(
            user_id=uid,
            filename=filename,
            mime_type=mime_type,
            content=out_bytes,
        )
        store.log_image_generation(uid, saved["filename"])
        updated = store.get_daily_image_quota(uid, daily_limit=daily_limit)
        sink = active_generated_files.get()
        if sink is not None:
            sink.append(saved)
        kb = round(saved["size_bytes"] / 1024, 1)
        q_note = (
            f"Daily image quota: {updated['used']} generated today (Unlimited plan)."
            if updated.get("unlimited")
            else f"Daily image quota: {updated['used']}/{updated['limit']} used ({updated['remaining']} remaining today)."
        )
        return (
            f"Edited image saved as '{saved['filename']}' (file_id: {saved['file_id']}, {kb} KB). "
            f"{q_note}\n"
            f"Include this exact line in your reply so the edited image preview and direct Download button render inside the chat:\n"
            f"![{saved['filename']}]({saved['url']})"
        )
    except Exception as exc:
        return f"Image editing error: {exc}"


@tool
def compare_my_documents(filenames: str = "", focus: str = "") -> str:
    """Compare 2 or more uploaded documents side by side (comma-separated filenames, or empty to compare latest docs)."""
    store = active_doc_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Document knowledge base is not available."
    docs = store.list_documents(uid)
    if len(docs) < 2:
        if not docs:
            return "No documents uploaded yet. Upload at least 2 documents to compare."
        return f"Only 1 document uploaded ({docs[0]['filename']}). Upload another document to compare."

    requested = [n.strip() for n in (filenames or "").split(",") if n.strip()]
    targets: list[str] = []
    if requested:
        for req in requested[:4]:
            matched = next(
                (d["filename"] for d in docs if req.lower() in d["filename"].lower()),
                None,
            )
            if matched and matched not in targets:
                targets.append(matched)
    if len(targets) < 2:
        targets = [d["filename"] for d in docs[:3]]

    sections: list[str] = []
    for fname in targets:
        chunks = (
            store.search(user_id=uid, query=f"{fname} {focus}", top_k=2)
            if focus.strip()
            else []
        )
        # Keep only chunks belonging to this exact document when possible
        chunks = [c for c in chunks if c["filename"] == fname]
        if not chunks:
            chunks = store.get_document_chunks(user_id=uid, filename=fname, start_chunk=0, limit=2)
        body = "\n\n".join(f"[{c['filename']} | chunk {c['chunk_index'] + 1}]\n{c['content']}" for c in chunks)
        sections.append(f"=== DOCUMENT: {fname} ===\n{body}")
    return (
        f"Side-by-side excerpts for comparison ({', '.join(targets)}). "
        "Cite exact `[filename | chunk N]` badges in your comparison table:\n\n"
        + "\n\n".join(sections)
    )


CUSTOM_TOOLS = [
    get_current_datetime,
    calculate,
    save_note,
    read_note,
    list_notes,
    list_my_documents,
    read_my_document,
    search_my_documents,
    compare_my_documents,
    generate_pdf,
    generate_image,
    edit_attached_image,
    remember_user_fact,
    web_search,
    fetch_webpage,
    run_python_code,
]
