import hashlib
import io
import math
import re
import struct
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import sqlite_vec
from pypdf import PdfReader

from app.db import Database

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
ALLOWED_DOC_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".txt", ".md", ".py", ".json", ".csv", ".log"}
MAX_DOC_BYTES = 10 * 1024 * 1024  # 10 MB
EMBED_DIM = 128


def _extract_docx_text(raw_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    paragraphs = []
    for para in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
        runs = [
            node.text
            for node in para.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")
            if node.text
        ]
        if runs:
            paragraphs.append("".join(runs))
    return "\n\n".join(paragraphs)


def _extract_xlsx_text(raw_bytes: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            for si in ss_root.iter(f"{ns}si"):
                shared_strings.append("".join(t.text or "" for t in si.iter(f"{ns}t")))

        sheet_names = sorted(
            n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        lines: list[str] = []
        for sname in sheet_names:
            root = ET.fromstring(zf.read(sname))
            lines.append(f"[{Path(sname).stem}]")
            for row in root.iter(f"{ns}row"):
                cells: list[str] = []
                for c in row.iter(f"{ns}c"):
                    ctype = c.attrib.get("t", "")
                    val_el = c.find(f"{ns}v")
                    if val_el is not None and val_el.text is not None:
                        val = val_el.text
                        if ctype == "s" and val.isdigit() and int(val) < len(shared_strings):
                            val = shared_strings[int(val)]
                        cells.append(val)
                    else:
                        inline_t = "".join(t.text or "" for t in c.iter(f"{ns}t"))
                        if inline_t:
                            cells.append(inline_t)
                if cells:
                    lines.append(" | ".join(cells))
        return "\n".join(lines)


def extract_document_text(filename: str, raw_bytes: bytes) -> str:
    """Extract readable plain text from uploaded PDF, DOCX, XLSX, or text documents."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_DOC_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_DOC_EXTENSIONS))}"
        )
    if len(raw_bytes) > MAX_DOC_BYTES:
        raise ValueError("File exceeds maximum size of 10 MB.")

    if ext == ".pdf":
        reader = PdfReader(io.BytesIO(raw_bytes))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
        text = "\n\n".join(p for p in pages if p)
    elif ext == ".docx":
        text = _extract_docx_text(raw_bytes)
    elif ext == ".xlsx":
        text = _extract_xlsx_text(raw_bytes)
    else:
        text = raw_bytes.decode("utf-8", errors="replace")

    cleaned = text.strip()
    if not cleaned:
        raise ValueError("No readable text found in the uploaded file.")
    return cleaned


def chunk_text(text: str, chunk_size: int = 900, overlap: int = 150) -> list[str]:
    """Split text into overlapping chunks for retrieval."""
    if len(text) <= chunk_size:
        return [text]
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(text):
        piece = text[start : start + chunk_size].strip()
        if piece:
            chunks.append(piece)
        start += step
    return chunks


def _tokenize(text: str) -> list[str]:
    return [w.lower() for w in _WORD_RE.findall(text)]


def embed_text(text: str, dim: int = EMBED_DIM) -> list[float]:
    """Build a deterministic L2-normalized semantic vector from tokens and character n-grams."""
    vec = [0.0] * dim
    tokens = _tokenize(text)
    features: list[str] = list(tokens)
    for tok in tokens:
        if len(tok) >= 4:
            for i in range(len(tok) - 2):
                features.append(f"3g:{tok[i : i + 3]}")
    for i in range(len(tokens) - 1):
        features.append(f"2w:{tokens[i]}_{tokens[i + 1]}")

    for feat in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        idx = h % dim
        sign = 1.0 if ((h >> 8) & 1) else -1.0
        vec[idx] += sign

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def _pack_f32(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def _unpack_f32(blob: bytes | memoryview) -> list[float]:
    raw = bytes(blob)
    count = len(raw) // 4
    return list(struct.unpack(f"<{count}f", raw))


class DocumentStore:
    """Per-user PostgreSQL/SQLite hybrid semantic + BM25 RAG store."""

    def __init__(self, db_path: Path, database_url: str = "") -> None:
        self.db = Database(db_path=db_path, database_url=database_url)
        self._vec_enabled = False
        if not self.db.is_postgres and self.db._sqlite_conn is not None:
            try:
                self.db._sqlite_conn.enable_load_extension(True)
                sqlite_vec.load(self.db._sqlite_conn)
                self.db._sqlite_conn.enable_load_extension(False)
                self._vec_enabled = True
            except Exception:
                self._vec_enabled = False
        self._init_schema()

    def _init_schema(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS user_documents (
                doc_id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                char_count INTEGER NOT NULL,
                chunk_count INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
            """,
            commit=True,
        )
        self.db.execute(
            f"""
            CREATE TABLE IF NOT EXISTS document_chunks (
                chunk_id {self.db.auto_id_col},
                doc_id TEXT NOT NULL,
                user_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                embedding {self.db.blob_col}
            )
            """,
            commit=True,
        )
        self.db.ensure_column("document_chunks", "embedding", self.db.blob_col)
        if self._vec_enabled:
            self.db.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[{EMBED_DIM}])",
                commit=True,
            )

    def add_document(self, user_id: str, filename: str, raw_bytes: bytes) -> dict:
        """Extract, chunk, embed, and index an uploaded file for `user_id`."""
        safe_name = Path(filename).name
        text = extract_document_text(safe_name, raw_bytes)
        chunks = chunk_text(text)

        doc_id = uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        self.db.execute(
            """
            INSERT INTO user_documents (doc_id, user_id, filename, char_count, chunk_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (doc_id, user_id, safe_name, len(text), len(chunks), now),
            commit=True,
        )

        for idx, chunk_str in enumerate(chunks):
            vec_blob = _pack_f32(embed_text(chunk_str))
            chunk_id = self.db.insert_returning_id(
                """
                INSERT INTO document_chunks (doc_id, user_id, filename, chunk_index, content, embedding)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (doc_id, user_id, safe_name, idx, chunk_str, vec_blob),
                id_col="chunk_id",
            )
            if self._vec_enabled and chunk_id:
                self.db.execute(
                    "INSERT INTO vec_chunks (chunk_id, embedding) VALUES (?, ?)",
                    (chunk_id, vec_blob),
                    commit=True,
                )

        return {
            "doc_id": doc_id,
            "filename": safe_name,
            "char_count": len(text),
            "chunk_count": len(chunks),
            "created_at": now,
        }

    def list_documents(self, user_id: str) -> list[dict]:
        return self.db.fetchall(
            "SELECT doc_id, filename, char_count, chunk_count, created_at "
            "FROM user_documents WHERE user_id = ? ORDER BY created_at DESC",
            (user_id,),
        )

    def delete_document(self, user_id: str, doc_id: str) -> bool:
        if not self.db.fetchone(
            "SELECT 1 AS ok FROM user_documents WHERE doc_id = ? AND user_id = ?",
            (doc_id, user_id),
        ):
            return False
        if self._vec_enabled:
            rows = self.db.fetchall(
                "SELECT chunk_id FROM document_chunks WHERE doc_id = ? AND user_id = ?",
                (doc_id, user_id),
            )
            for r in rows:
                self.db.execute("DELETE FROM vec_chunks WHERE chunk_id = ?", (r["chunk_id"],), commit=True)
        self.db.execute("DELETE FROM document_chunks WHERE doc_id = ? AND user_id = ?", (doc_id, user_id), commit=True)
        self.db.execute("DELETE FROM user_documents WHERE doc_id = ? AND user_id = ?", (doc_id, user_id), commit=True)
        return True

    def search(self, user_id: str, query: str, top_k: int = 4) -> list[dict]:
        """Rank user document chunks using hybrid semantic similarity + BM25."""
        rows = self.db.fetchall(
            "SELECT chunk_id, filename, chunk_index, content, embedding FROM document_chunks WHERE user_id = ?",
            (user_id,),
        )
        if not rows:
            return []

        vec_scores: dict[int, float] = {}
        q_vec = embed_text(query) if query.strip() else []
        if self._vec_enabled and q_vec:
            q_blob = _pack_f32(q_vec)
            limit = min(max(top_k * 5, 20), len(rows))
            vec_rows = self.db.fetchall(
                "SELECT chunk_id, distance FROM vec_chunks WHERE embedding MATCH ? AND k = ?",
                (q_blob, limit),
            )
            for vr in vec_rows:
                sim = max(0.0, 1.0 - (float(vr["distance"]) ** 2) / 2.0)
                vec_scores[int(vr["chunk_id"])] = sim
        elif q_vec:
            for r in rows:
                if r.get("embedding"):
                    c_vec = _unpack_f32(r["embedding"])
                    sim = max(0.0, sum(a * b for a, b in zip(q_vec, c_vec)))
                    vec_scores[int(r["chunk_id"])] = sim

        q_tokens = _tokenize(query)
        docs_tokens = [_tokenize(r["content"]) for r in rows]
        n_docs = len(docs_tokens)
        avg_len = sum(len(t) for t in docs_tokens) / max(1, n_docs)

        df: Counter[str] = Counter()
        for tokens in docs_tokens:
            for term in set(tokens):
                df[term] += 1

        scored: list[tuple[float, dict]] = []
        k1, b = 1.5, 0.75
        q_lower = query.strip().lower()
        for row, tokens in zip(rows, docs_tokens):
            tf = Counter(tokens)
            dl = len(tokens) or 1
            bm25 = 0.0
            for term in set(q_tokens):
                freq = tf.get(term, 0)
                if freq == 0:
                    continue
                idf = math.log(1 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
                denom = freq + k1 * (1 - b + b * (dl / avg_len))
                bm25 += idf * ((freq * (k1 + 1)) / denom)
            if q_lower and q_lower in row["content"].lower():
                bm25 += 2.0

            sem = vec_scores.get(int(row["chunk_id"]), 0.0)
            total = bm25 + (2.5 * sem)
            if total > 0.15:
                scored.append((total, row))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            {
                "filename": r["filename"],
                "chunk_index": r["chunk_index"],
                "content": r["content"],
                "score": round(s, 4),
            }
            for s, r in scored[:top_k]
        ]

    def close(self) -> None:
        self.db.close()
