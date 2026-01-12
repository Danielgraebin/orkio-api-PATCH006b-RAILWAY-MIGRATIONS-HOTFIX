from __future__ import annotations
import os, time, json, logging, hashlib
from typing import Any, Dict
from fastapi import Request, Response
from prometheus_client import Counter, Histogram

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

logger = logging.getLogger("orkio")
logger.setLevel(LOG_LEVEL)
_handler = logging.StreamHandler()
_handler.setLevel(LOG_LEVEL)

class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base: Dict[str, Any] = {
            "ts": int(time.time() * 1000),
            "level": record.levelname,
            "msg": record.getMessage(),
            "logger": record.name,
        }
        extra = getattr(record, "extra", None)
        if isinstance(extra, dict):
            base.update(extra)
        return json.dumps(base, ensure_ascii=False)

_handler.setFormatter(JsonFormatter())
if not logger.handlers:
    logger.addHandler(_handler)

REQ_COUNTER = Counter("orkio_http_requests_total", "HTTP requests", ["method", "path", "status"])
REQ_LATENCY = Histogram("orkio_http_request_latency_seconds", "HTTP latency", ["method", "path"])
ERR_COUNTER = Counter("orkio_http_errors_total", "HTTP errors", ["path"])

# NOTE: org labels hashed to avoid high-cardinality
LLM_CALLS = Counter("orkio_llm_calls_total", "LLM calls", ["org", "model"])
LLM_TOKENS = Counter("orkio_llm_tokens_total", "LLM tokens", ["org", "type"])  # input|output

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}

def log(event: str, **fields: Any):
    # P0: never log raw message content; caller must sanitize before passing.
    logger.info(event, extra={"extra": fields})

def apply_security_headers(response: Response):
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)

def request_id_from(request: Request) -> str:
    rid = request.headers.get("x-request-id") or request.headers.get("x-correlation-id")
    return rid.strip() if rid else ""

def gen_request_id() -> str:
    import uuid
    return str(uuid.uuid4())

def path_key(path: str) -> str:
    return path.split("?")[0]

def org_hash(org_slug: str) -> str:
    # stable, low-cardinality label value
    h = hashlib.sha1((org_slug or "").encode("utf-8")).hexdigest()
    return h[:10] or "unknown"
