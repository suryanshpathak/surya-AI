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

from pypdf import PdfReader

try:
    import sqlite_vec
except ImportError:
    sqlite_vec = None

from app.db import Database

_WORD_RE = re.compile(r"[a-zA-Z0-9_]{2,}")
ALLOWED_DOC_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".xlsx",
    ".txt",
    ".md",
    ".py",
    ".json",
    ".csv",
    ".log",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
}
_IMAGE_DOC_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MAX_DOC_BYTES = 10 * 1024 * 1024  # 10 MB
EMBED_DIM = 128


def _extract_xml_paragraphs(xml_bytes: bytes) -> list[str]:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    root = ET.fromstring(xml_bytes)
    paragraphs: list[str] = []
    for para in root.iter(f"{ns}p"):
        runs = [node.text for node in para.iter(f"{ns}t") if node.text]
        if runs:
            text = "".join(runs).strip()
            if text:
                paragraphs.append(text)
    return paragraphs


def _extract_docx_text(raw_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = zf.namelist()
            if "word/document.xml" not in names:
                raise ValueError("Invalid DOCX file: missing word/document.xml.")
            parts: list[str] = []
            # Include headers, main body, footnotes, and footers when present.
            ordered_parts = (
                sorted(n for n in names if n.startswith("word/header") and n.endswith(".xml"))
                + ["word/document.xml"]
                + sorted(n for n in names if n.startswith("word/footnote") and n.endswith(".xml"))
                + sorted(n for n in names if n.startswith("word/footer") and n.endswith(".xml"))
            )
            for part_name in ordered_parts:
                try:
                    parts.extend(_extract_xml_paragraphs(zf.read(part_name)))
                except ET.ParseError as exc:
                    if part_name == "word/document.xml":
                        raise ValueError(f"Could not parse DOCX content: {exc}") from exc
    except zipfile.BadZipFile as exc:
        raise ValueError(
            "Invalid or corrupted .docx file. If this is an old binary .doc file, please save it as .docx or .pdf."
        ) from exc
    return "\n\n".join(parts)


def _extract_xlsx_text(raw_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            shared_strings: list[str] = []
            ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
            if "xl/sharedStrings.xml" in zf.namelist():
                ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in ss_root.iter(f"{ns}si"):
                    shared_strings.append("".join(t.text or "" for t in si.iter(f"{ns}t")))

            sheet_names = sorted(
                n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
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
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(f"Invalid or corrupted .xlsx file: {exc}") from exc


def _decode_text_bytes(raw_bytes: bytes) -> str:
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")
    return raw_bytes.decode("utf-8-sig", errors="replace")


def _ocr_image_bytes(
    raw_bytes: bytes,
    mime_type: str,
    api_key: str,
    model: str = "gemini-3.5-flash-lite",
) -> str:
    """Extract readable text from an image or scanned PDF page using Gemini multimodal vision."""
    if not api_key:
        raise ValueError(
            "OCR requires GOOGLE_API_KEY to be configured so scanned PDFs and photos can be read."
        )
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    prompt = (
        "Transcribe ALL readable text from this image accurately, preserving headings, tables, "
        "numbers, and bullet lists as clean plain text. Return only the extracted text."
    )
    last_exc: Exception | None = None
    for mname in (model, "gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-2.5-flash"):
        try:
            resp = client.models.generate_content(
                model=mname,
                contents=[prompt, types.Part.from_bytes(data=raw_bytes, mime_type=mime_type)],
            )
            txt = (getattr(resp, "text", None) or "").strip()
            if txt:
                return txt
        except Exception as exc:
            last_exc = exc
            continue
    if last_exc is not None:
        raise ValueError(f"OCR failed: {last_exc}") from last_exc
    return ""


def _ocr_scanned_pdf(reader: PdfReader, api_key: str, max_pages: int = 5) -> str:
    if not api_key:
        return ""
    extracted_pages: list[str] = []
    for p_idx, page in enumerate(reader.pages[:max_pages]):
        images = getattr(page, "images", None) or []
        for img_file in images[:2]:
            data = getattr(img_file, "data", None)
            if not data:
                continue
            name = str(getattr(img_file, "name", "")).lower()
            mime = "image/png" if name.endswith(".png") else "image/jpeg"
            try:
                page_text = _ocr_image_bytes(bytes(data), mime, api_key=api_key)
                if page_text:
                    extracted_pages.append(f"[Page {p_idx + 1} OCR]\n{page_text}")
            except Exception:
                continue
    return "\n\n".join(extracted_pages)


def extract_document_text(
    filename: str,
    raw_bytes: bytes,
    api_key: str = "",
) -> str:
    """Extract readable plain text from uploaded PDF (with OCR fallback), DOCX, XLSX, images, or text documents."""
    ext = Path(filename).suffix.lower()
    if ext == ".doc":
        raise ValueError(
            "Legacy .doc format is not supported. Please convert/save the file as .docx or .pdf and upload again."
        )
    if ext not in ALLOWED_DOC_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext}'. Allowed: {', '.join(sorted(ALLOWED_DOC_EXTENSIONS))}"
        )
    if not raw_bytes:
        raise ValueError("The uploaded file is empty.")
    if len(raw_bytes) > MAX_DOC_BYTES:
        raise ValueError("File exceeds maximum size of 10 MB.")

    # Verify magic bytes so spoofed extensions cannot bypass document parsing.
    if ext == ".pdf" and not raw_bytes.lstrip()[:5].startswith(b"%PDF-"):
        raise ValueError("Invalid PDF file: missing PDF header signature.")
    if ext in {".docx", ".xlsx"} and not raw_bytes.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        msg = (
            "Invalid or corrupted .docx file. If this is an old binary .doc file, please save it as .docx or .pdf."
            if ext == ".docx"
            else "Invalid or corrupted .xlsx file: missing ZIP/OOXML signature."
        )
        raise ValueError(msg)
    if ext == ".png" and not raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("Invalid PNG image file signature.")
    if ext in {".jpg", ".jpeg"} and not raw_bytes.startswith(b"\xff\xd8\xff"):
        raise ValueError("Invalid JPEG image file signature.")
    if ext == ".webp" and not (raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP"):
        raise ValueError("Invalid WebP image file signature.")

    if ext in _IMAGE_DOC_MIMES:
        text = _ocr_image_bytes(raw_bytes, _IMAGE_DOC_MIMES[ext], api_key=api_key)
    elif ext == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(raw_bytes))
            if reader.is_encrypted:
                raise ValueError("This PDF is password-protected/encrypted and cannot be scanned.")
            pages = [(page.extract_text() or "").strip() for page in reader.pages]
            text = "\n\n".join(p for p in pages if p)
            if not text.strip() and api_key:
                text = _ocr_scanned_pdf(reader, api_key=api_key)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"Could not read PDF file: {exc}") from exc
        if not text.strip():
            raise ValueError(
                "No readable text found in this PDF. Scanned/image-only PDFs cannot be extracted without OCR."
            )
    elif ext == ".docx":
        text = _extract_docx_text(raw_bytes)
    elif ext == ".xlsx":
        text = _extract_xlsx_text(raw_bytes)
    else:
        text = _decode_text_bytes(raw_bytes)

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
        if sqlite_vec is not None and not self.db.is_postgres and self.db._sqlite_conn is not None:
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

    def add_document(
        self,
        user_id: str,
        filename: str,
        raw_bytes: bytes,
        api_key: str = "",
    ) -> dict:
        """Extract, chunk, embed, and index an uploaded file (or scanned image via OCR) for `user_id`."""
        safe_name = Path(filename).name
        text = extract_document_text(safe_name, raw_bytes, api_key=api_key)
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

        try:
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
        except Exception:
            self.delete_document(user_id, doc_id)
            raise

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

    def get_document_chunks(
        self,
        user_id: str,
        filename: str = "",
        start_chunk: int = 0,
        limit: int = 6,
    ) -> list[dict]:
        """Return ordered chunks for a user's document (defaults to most recently uploaded)."""
        docs = self.list_documents(user_id)
        if not docs:
            return []

        target_doc = None
        cleaned_name = filename.strip().lower()
        if cleaned_name:
            for d in docs:
                if d["filename"].lower() == cleaned_name:
                    target_doc = d
                    break
            if target_doc is None:
                for d in docs:
                    if cleaned_name in d["filename"].lower():
                        target_doc = d
                        break
        else:
            target_doc = docs[0]

        if target_doc is None:
            return []

        safe_start = max(0, int(start_chunk))
        safe_limit = max(1, min(int(limit), 12))
        rows = self.db.fetchall(
            "SELECT filename, chunk_index, content FROM document_chunks "
            "WHERE user_id = ? AND doc_id = ? AND chunk_index >= ? "
            "ORDER BY chunk_index ASC LIMIT ?",
            (user_id, target_doc["doc_id"], safe_start, safe_limit),
        )
        return rows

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
        user_chunk_ids = {int(r["chunk_id"]) for r in rows}
        if self._vec_enabled and q_vec:
            q_blob = _pack_f32(q_vec)
            limit = min(max(top_k * 5, 20), max(len(rows), 20))
            try:
                vec_rows = self.db.fetchall(
                    "SELECT chunk_id, distance FROM vec_chunks WHERE embedding MATCH ? AND k = ?",
                    (q_blob, limit),
                )
                for vr in vec_rows:
                    cid = int(vr["chunk_id"])
                    if cid in user_chunk_ids:
                        sim = max(0.0, 1.0 - (float(vr["distance"]) ** 2) / 2.0)
                        vec_scores[cid] = sim
            except Exception:
                vec_scores = {}

        if q_vec:
            # Ensure every chunk belonging to this user is scored even if vec_chunks
            # returned other users' chunks or is out of sync (e.g. Postgres/SQLite migration).
            for r in rows:
                cid = int(r["chunk_id"])
                if cid not in vec_scores and r.get("embedding"):
                    c_vec = _unpack_f32(r["embedding"])
                    sim = max(0.0, sum(a * b for a, b in zip(q_vec, c_vec)))
                    vec_scores[cid] = sim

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
