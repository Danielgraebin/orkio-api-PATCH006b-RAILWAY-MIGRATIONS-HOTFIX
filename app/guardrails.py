from __future__ import annotations
import os, re
from typing import Tuple

MAX_PROMPT_CHARS = int(os.getenv("MAX_PROMPT_CHARS", "8000"))
ENABLE_PII_REDACTION = os.getenv("ENABLE_PII_REDACTION", "true").lower() in ("1","true","yes","y")

EMAIL_RE = re.compile(r"([a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+)")
PHONE_RE = re.compile(r"(\+?\d[\d\s().-]{7,}\d)")

def enforce_prompt_limits(text: str) -> str:
    if not text:
        return text
    return text[:MAX_PROMPT_CHARS] if len(text) > MAX_PROMPT_CHARS else text

def redact_pii(text: str) -> Tuple[str, dict]:
    if not ENABLE_PII_REDACTION or not text:
        return text, {"email": 0, "phone": 0}
    email_matches = EMAIL_RE.findall(text)
    phone_matches = PHONE_RE.findall(text)
    out = EMAIL_RE.sub("[REDACTED_EMAIL]", text)
    out = PHONE_RE.sub("[REDACTED_PHONE]", out)
    return out, {"email": len(email_matches), "phone": len(phone_matches)}
