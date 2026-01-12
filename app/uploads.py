from __future__ import annotations
import zipfile, io

def is_pdf(content: bytes) -> bool:
    return content[:5] == b"%PDF-"

def is_zip(content: bytes) -> bool:
    return content[:2] == b"PK"

def is_docx(content: bytes) -> bool:
    # DOCX is a ZIP containing '[Content_Types].xml'
    if not is_zip(content):
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            names = set(z.namelist())
            return "[Content_Types].xml" in names
    except Exception:
        return False

def is_text(content: bytes) -> bool:
    # heuristic: mostly decodable
    try:
        content.decode("utf-8")
        return True
    except Exception:
        return False
