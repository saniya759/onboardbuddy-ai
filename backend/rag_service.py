"""Custom Company Handbook upload, chunking, and RAG retrieval per tenant."""

from __future__ import annotations

import io
import math
import re
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

from backend import database as db
from backend import mongo_db

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}
STOP_WORDS = {
    "the", "and", "for", "are", "but", "not", "you", "all", "can", "was", "with", "that",
    "this", "from", "have", "your", "what", "when", "where", "how", "who", "whom", "will",
    "should", "into", "about", "our", "any", "per", "day", "days", "kya", "hai", "hain",
    "aur", "ke", "ka", "ki", "ko", "me", "mein", "se", "par", "bhi", "mera", "mujhe",
}


def extract_text_from_upload(filename: str, data: bytes) -> tuple[str, str]:
    """Extract plain text from PDF, DOCX, TXT, or MD file bytes."""
    ext = Path(filename or "doc.txt").suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{ext}'. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS))}."
        )

    if ext in {".txt", ".md"}:
        return data.decode("utf-8", errors="ignore"), ext.lstrip(".")

    if ext == ".pdf":
        try:
            from pypdf import PdfReader
        except ImportError as exc:
            raise RuntimeError("PDF support requires 'pypdf'. Install with: pip install pypdf") from exc
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(pages), "pdf"

    if ext == ".docx":
        try:
            from docx import Document
        except ImportError as exc:
            raise RuntimeError(
                "DOCX support requires 'python-docx'. Install with: pip install python-docx"
            ) from exc
        doc = Document(io.BytesIO(data))
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        return "\n\n".join(paragraphs), "docx"

    raise ValueError(f"Unsupported file type '{ext}'.")


def _tokenize(text: str) -> list[str]:
    return [
        t for t in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(t) > 1 and t not in STOP_WORDS
    ]


def chunk_text(text: str, chunk_size: int = 650, overlap: int = 120) -> list[dict[str, Any]]:
    """Split handbook text into overlapping chunks with top keywords for retrieval."""
    cleaned = re.sub(r"\r\n?", "\n", text or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    if not cleaned:
        return []

    paragraphs = [p.strip() for p in cleaned.split("\n\n") if p.strip()]
    raw_chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                raw_chunks.append(current.strip())
                current = ""
            start = 0
            while start < len(para):
                end = start + chunk_size
                piece = para[start:end].strip()
                if piece:
                    raw_chunks.append(piece)
                start += max(1, chunk_size - overlap)
            continue

        if len(current) + len(para) + 2 <= chunk_size:
            current = f"{current}\n\n{para}".strip()
        else:
            if current:
                raw_chunks.append(current.strip())
            tail = current[-overlap:].strip() if overlap and len(current) > overlap else ""
            current = f"{tail}\n\n{para}".strip() if tail else para

    if current:
        raw_chunks.append(current.strip())

    result: list[dict[str, Any]] = []
    for chunk in raw_chunks:
        counts = Counter(_tokenize(chunk))
        top_keywords = [word for word, _ in counts.most_common(12)]
        result.append({"text": chunk, "keywords": top_keywords})
    return result


def ingest_handbook_file(
    company_id: str,
    filename: str,
    data: bytes,
    title: str = "",
    uploaded_by: str = "",
) -> dict[str, Any]:
    if not db.use_mongodb():
        raise RuntimeError("Custom handbook upload requires MongoDB backend (DB_BACKEND=mongodb).")
    if not data:
        raise ValueError("Uploaded file is empty.")
    if len(data) > 10 * 1024 * 1024:
        raise ValueError("File exceeds maximum allowed size of 10 MB.")

    text, file_type = extract_text_from_upload(filename, data)
    chunks = chunk_text(text)
    if not chunks:
        raise ValueError("Could not extract readable text from this file.")

    doc_id = f"doc_{uuid.uuid4().hex[:10]}"
    clean_title = (title or "").strip() or Path(filename).stem.replace("_", " ").replace("-", " ").title()
    saved = mongo_db.save_handbook_document(
        company_id=company_id,
        doc_id=doc_id,
        title=clean_title,
        filename=Path(filename).name,
        file_type=file_type,
        chunks=chunks,
        uploaded_by=uploaded_by,
    )
    return saved


def search_company_handbook(
    query: str,
    company_id: str | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Retrieve best matching chunks from the company's uploaded MongoDB handbook using TF-IDF scoring."""
    if not db.use_mongodb():
        return []
    cid = (company_id or "").strip() or "default"
    chunks = mongo_db.get_handbook_chunks(cid)
    if not chunks:
        return []

    query_tokens = _tokenize(query)
    if not query_tokens:
        return []

    doc_tokens_list = [_tokenize(f"{c.get('title', '')} {c.get('text', '')}") for c in chunks]
    num_docs = len(chunks)
    df: Counter[str] = Counter()
    for tokens in doc_tokens_list:
        for tok in set(tokens):
            df[tok] += 1

    scored: list[tuple[float, dict[str, Any]]] = []
    q_lower = (query or "").lower()
    for chunk, tokens in zip(chunks, doc_tokens_list):
        if not tokens:
            continue
        tf = Counter(tokens)
        score = 0.0
        for qt in set(query_tokens):
            if qt in tf:
                idf = math.log((num_docs + 1) / (df[qt] + 1)) + 1.0
                score += tf[qt] * idf
            if qt in chunk.get("keywords", []):
                score += 1.5
        if q_lower and len(q_lower) >= 4 and q_lower in chunk.get("text", "").lower():
            score += 4.0
        if chunk.get("title") and any(qt in chunk["title"].lower() for qt in query_tokens):
            score += 2.0

        if score > 0:
            scored.append((score, chunk))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {
            "id": f"{c['doc_id']}#{c['chunk_index']}",
            "doc_id": c["doc_id"],
            "title": c["title"],
            "policy": c["text"],
            "score": round(score, 2),
            "source": "uploaded_handbook",
        }
        for score, c in scored[:top_k]
    ]
