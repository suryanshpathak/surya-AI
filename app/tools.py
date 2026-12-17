import ast
import contextvars
import ipaddress
import operator
import re
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from ddgs import DDGS
from langchain_core.tools import tool
from app.config import NOTES_DIR

# Request-scoped execution context so tools isolate data per logged-in user.
active_user_id: contextvars.ContextVar[str] = contextvars.ContextVar("active_user_id", default="shared")
active_doc_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_doc_store", default=None)
active_memory_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_memory_store", default=None)
active_note_store: contextvars.ContextVar[Any] = contextvars.ContextVar("active_note_store", default=None)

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
def search_my_documents(query: str) -> str:
    """Search the current user's uploaded PDFs and text documents for relevant facts."""
    store = active_doc_store.get()
    uid = active_user_id.get()
    if store is None or not uid:
        return "Document knowledge base is not available."
    matches = store.search(user_id=uid, query=query, top_k=4)
    if not matches:
        return "No matching passages found in your uploaded documents."
    formatted = [
        f"[{m['filename']} | chunk {m['chunk_index'] + 1}]\n{m['content']}"
        for m in matches
    ]
    return "\n\n---\n\n".join(formatted)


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


@tool
def web_search(query: str) -> str:
    """Search the live web for recent information, news, documentation, or facts."""
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, max_results=5))
        if not results:
            return "No web search results found."
        lines = []
        for item in results:
            title = item.get("title", "Untitled")
            href = item.get("href", "")
            body = item.get("body", "")
            lines.append(f"- {title}\n  URL: {href}\n  {body}")
        return "\n".join(lines)
    except Exception as exc:
        return f"Web search error: {exc}"


@tool
def fetch_webpage(url: str) -> str:
    """Fetch and extract readable text from a public http/https webpage URL."""
    if not _is_public_http_url(url):
        return "Blocked URL: only public http/https URLs are allowed."
    try:
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(url, headers={"User-Agent": "SuryaAI/1.0"})
            resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())
        return text[:6000] if text else "Page returned no readable text."
    except Exception as exc:
        return f"Failed to fetch webpage: {exc}"


@tool
def run_python_code(code: str) -> str:
    """Run a short Python snippet in isolated mode (5s timeout) for calculations or data processing."""
    if len(code) > 4000:
        return "Code snippet too long (max 4000 characters)."
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code],
            capture_output=True,
            text=True,
            timeout=5,
        )
        output = (proc.stdout or "") + (f"\nSTDERR:\n{proc.stderr}" if proc.stderr else "")
        output = output.strip() or "(completed with no printed output)"
        return output[:4000]
    except subprocess.TimeoutExpired:
        return "Execution timed out after 5 seconds."
    except Exception as exc:
        return f"Execution error: {exc}"


CUSTOM_TOOLS = [
    get_current_datetime,
    calculate,
    save_note,
    read_note,
    list_notes,
    search_my_documents,
    remember_user_fact,
    web_search,
    fetch_webpage,
    run_python_code,
]
