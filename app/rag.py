from __future__ import annotations
import os, re
from typing import List
from openai import OpenAI
from pypdf import PdfReader
from docx import Document
from .openai_retry import call_with_retry

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_EMBEDDING_MODEL = os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small")
RAG_CHUNK_CHARS = int(os.getenv("RAG_CHUNK_CHARS", "1200"))
RAG_CHUNK_OVERLAP = int(os.getenv("RAG_CHUNK_OVERLAP", "200"))

client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

def require_openai():
    if not client:
        raise RuntimeError("OPENAI_API_KEY não configurada")

def chunk_text(text: str) -> List[str]:
    text = text.replace("\r\n","\n").strip()
    if not text:
        return []
    chunks = []
    i = 0
    while i < len(text):
        j = min(len(text), i + RAG_CHUNK_CHARS)
        chunks.append(text[i:j])
        i = max(i + 1, j - RAG_CHUNK_OVERLAP)
    return chunks

def embed(texts: List[str]) -> List[List[float]]:
    require_openai()
    def _do():
        resp = client.embeddings.create(model=OPENAI_EMBEDDING_MODEL, input=texts)
        return [d.embedding for d in resp.data]
    return call_with_retry(_do)

def extract_text_from_upload(filename: str, content: bytes) -> str:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        import io
        reader = PdfReader(io.BytesIO(content))
        parts = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                pass
        return "\n".join(parts).strip()
    if name.endswith(".docx"):
        import io
        doc = Document(io.BytesIO(content))
        return "\n".join([p.text for p in doc.paragraphs]).strip()
    return content.decode("utf-8", errors="ignore").strip()

def snippet(text: str, max_len: int = 240) -> str:
    t = re.sub(r"\s+"," ", (text or "")).strip()
    return (t[:max_len] + "…") if len(t) > max_len else t
