from __future__ import annotations

import os, json, time
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException, Depends, Header, UploadFile, File, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session
from sqlalchemy import select, desc, func
from openai import OpenAI
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST

from .db import get_db
from .models import User, Thread, Message, File as DbFile, Chunk, AuditLog
from .security import hash_password, verify_password, issue_token, decode_token, bearer, new_id, require_admin, assert_jwt_secret_or_fail
from .rate_limit import enforce_rate_limit
from .rag import extract_text_from_upload, chunk_text, embed, snippet
from .openai_retry import call_with_retry
from .observability import (
    log, apply_security_headers, request_id_from, gen_request_id, path_key,
    REQ_COUNTER, REQ_LATENCY, ERR_COUNTER, LLM_CALLS, LLM_TOKENS, org_hash
)
from .guardrails import enforce_prompt_limits, redact_pii
from .uploads import is_pdf, is_docx, is_text

APP_NAME = os.getenv("APP_NAME", "Orkio API")
APP_VERSION = os.getenv("APP_VERSION", "5.1.1")
APP_ENV = os.getenv("APP_ENV", os.getenv("ENV", "production"))

def _clean_env(val: str) -> str:
    # Railway/CI sometimes store values wrapped in quotes; also remove accidental newlines.
    v = (val or "").strip()
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        v = v[1:-1].strip()
    return v.replace("\r", "").replace("\n", "").strip()


CORS_ORIGINS = _clean_env(os.getenv("CORS_ORIGINS", ""))
TENANT_MODE = _clean_env(os.getenv("TENANT_MODE", "multi")) or "multi"
DEFAULT_TENANT = _clean_env(os.getenv("DEFAULT_TENANT", "public")) or "public"
OPENAI_API_KEY = _clean_env(os.getenv("OPENAI_API_KEY",""))
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "6"))

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "20"))
UPLOAD_ALLOW_EXT = [x.strip().lower() for x in os.getenv("UPLOAD_ALLOW_EXT", "pdf,docx,txt,md").split(",") if x.strip()]
UPLOAD_ALLOW_MIME = [x.strip().lower() for x in os.getenv("UPLOAD_ALLOW_MIME", "").split(",") if x.strip()]

SSE_HEARTBEAT_SECS = int(os.getenv("SSE_HEARTBEAT_SECS", "15"))

client = OpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

def require_openai():
    if not client:
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY não configurada no backend")

def org_from_headers(x_org_slug: Optional[str], token_org: Optional[str]) -> str:
    if x_org_slug and x_org_slug.strip():
        return x_org_slug.strip()
    if token_org and token_org.strip():
        return token_org.strip()
    return DEFAULT_TENANT

def tenant_key(org_slug: str) -> str:
    return org_slug if TENANT_MODE == "multi" else DEFAULT_TENANT

def safe_filename(name: str) -> str:
    import re
    name = (name or "upload").strip()
    name = re.sub(r"[^a-zA-Z0-9._-]+", "_", name)
    return name[:180] if len(name) > 180 else name

def validate_upload(filename: str, mime_type: str | None):
    ext = (filename.split(".")[-1].lower() if "." in filename else "")
    if ext and ext not in UPLOAD_ALLOW_EXT:
        raise HTTPException(status_code=415, detail=f"Extensão não permitida: .{ext}")
    if UPLOAD_ALLOW_MIME and (mime_type or "").lower() not in UPLOAD_ALLOW_MIME:
        raise HTTPException(status_code=415, detail=f"MIME não permitido: {mime_type}")

def audit(
    db: Session, org_slug: str, user_id: Optional[str], action: str,
    request_id: Optional[str] = None, path: Optional[str] = None,
    status_code: Optional[int] = None, latency_ms: Optional[int] = None,
    meta: Optional[Dict[str, Any]] = None
):
    a = AuditLog(
        id=new_id(), org_slug=org_slug, user_id=user_id, action=action,
        request_id=request_id, path=path, status_code=status_code, latency_ms=latency_ms,
        meta=json.dumps(meta) if meta else None, created_at=int(time.time())
    )
    db.add(a)
    db.commit()

# ---------- Pydantic Models ----------
class RegisterIn(BaseModel):
    org_slug: str = Field(default="public", min_length=1, max_length=64)
    email: EmailStr
    name: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=8, max_length=128)

class LoginIn(BaseModel):
    org_slug: str = Field(default="public", min_length=1, max_length=64)
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"

class MeOut(BaseModel):
    id: str
    email: str
    name: str
    org_slug: str

class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = APP_VERSION

class ThreadCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=256)

class ThreadOut(BaseModel):
    id: str
    title: str
    created_at: int

class MessageOut(BaseModel):
    id: str
    role: str
    content: str
    created_at: int

class ChatIn(BaseModel):
    thread_id: str
    message: str = Field(min_length=1, max_length=50000)
    top_k: int = Field(default=RAG_TOP_K, ge=0, le=20)

class Citation(BaseModel):
    file_id: str
    filename: str
    chunk_id: str
    score: float
    snippet: str

class ChatDone(BaseModel):
    done: bool = True
    citations: List[Citation] = []
    thread_id: str
    request_id: str

class FileOut(BaseModel):
    id: str
    filename: str
    bytes: int
    created_at: int

# ---------- App ----------
app = FastAPI(title=APP_NAME, version=APP_VERSION)

# P0: fail-fast secret checks at startup
assert_jwt_secret_or_fail(APP_ENV)

# P0: CORS hardening
if CORS_ORIGINS.strip() == "*":
    if APP_ENV.lower() in ("development","dev","local"):
        allow_origins = ["*"]
    else:
        raise RuntimeError("CORS_ORIGINS='*' é proibido em produção. Defina allowlist explícita.")
else:
    allow_origins = [_clean_env(o) for o in CORS_ORIGINS.split(",") if _clean_env(o)]
    if not allow_origins and APP_ENV.lower() not in ("development","dev","local"):
        raise RuntimeError("CORS_ORIGINS vazio em produção. Defina allowlist explícita.")

app.add_middleware(
    CORSMiddleware,
    allow_origins=allow_origins or ["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def obs_middleware(request: Request, call_next):
    start = time.time()
    rid = request_id_from(request) or gen_request_id()
    request.state.request_id = rid

    try:
        response: Response = await call_next(request)
    except Exception as e:
        ERR_COUNTER.labels(path=path_key(request.url.path)).inc()
        log("http.exception", request_id=rid, path=request.url.path, error=str(e))
        raise

    elapsed = time.time() - start
    REQ_COUNTER.labels(method=request.method, path=path_key(request.url.path), status=str(response.status_code)).inc()
    REQ_LATENCY.labels(method=request.method, path=path_key(request.url.path)).observe(elapsed)

    response.headers["X-Request-Id"] = rid
    apply_security_headers(response)
    log("http.request", request_id=rid, method=request.method, path=request.url.path, status=response.status_code, latency_ms=int(elapsed*1000))
    return response

@app.get("/api/health", response_model=HealthResponse)
def health():
    return HealthResponse()

@app.get("/api/metrics")
def metrics():
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)

# ---------- Auth dependency ----------
def current_user(
    request: Request,
    db: Session = Depends(get_db),
    authorization: Optional[str] = Header(default=None),
    x_org_slug: Optional[str] = Header(default=None),
) -> User:
    tok = bearer(authorization)
    payload = decode_token(tok)
    org_slug = tenant_key(org_from_headers(x_org_slug, payload.get("org")))
    enforce_rate_limit(request, payload.get("sub"), org_slug)

    u = db.execute(select(User).where(User.id == payload.get("sub"), User.org_slug == org_slug)).scalar_one_or_none()
    if not u:
        raise HTTPException(status_code=401, detail="Usuário não encontrado")
    return u

# ---------- Routes: Auth ----------
@app.post("/api/auth/register", response_model=MeOut)
def register(body: RegisterIn, request: Request, db: Session = Depends(get_db)):
    rid = getattr(request.state, "request_id", "")
    org = tenant_key(body.org_slug)
    exists = db.execute(select(User).where(User.org_slug == org, User.email == body.email)).scalar_one_or_none()
    if exists:
        raise HTTPException(status_code=409, detail="Usuário já existe nesta organização")
    salt = new_id().replace("-","")
    u = User(
        id=new_id(), org_slug=org, email=body.email, name=body.name,
        salt=salt, pw_hash=hash_password(body.password, salt),
        created_at=int(time.time()),
    )
    db.add(u); db.commit()
    audit(db, org, u.id, "auth.register", request_id=rid, path="/api/auth/register", status_code=200, meta={"email": body.email})
    return MeOut(id=u.id, email=u.email, name=u.name, org_slug=org)

@app.post("/api/auth/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    rid = getattr(request.state, "request_id", "")
    org = tenant_key(body.org_slug)
    enforce_rate_limit(request, None, org)
    u = db.execute(select(User).where(User.org_slug == org, User.email == body.email)).scalar_one_or_none()
    if not u or not verify_password(body.password, u.salt, u.pw_hash):
        audit(db, org, None, "auth.login_failed", request_id=rid, path="/api/auth/login", status_code=401, meta={"email": body.email})
        raise HTTPException(status_code=401, detail="Credenciais inválidas")
    audit(db, org, u.id, "auth.login", request_id=rid, path="/api/auth/login", status_code=200, meta={"email": body.email})
    return TokenOut(access_token=issue_token(u.id, org))

@app.get("/api/me", response_model=MeOut)
def me(user: User = Depends(current_user)):
    return MeOut(id=user.id, email=user.email, name=user.name, org_slug=user.org_slug)

# ---------- Threads ----------
@app.post("/api/threads", response_model=ThreadOut)
def create_thread(body: ThreadCreateIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rid = getattr(request.state, "request_id", "")
    t = Thread(id=new_id(), org_slug=user.org_slug, title=body.title, created_at=int(time.time()))
    db.add(t); db.commit()
    audit(db, user.org_slug, user.id, "thread.create", request_id=rid, path="/api/threads", status_code=200, meta={"thread_id": t.id})
    return ThreadOut(id=t.id, title=t.title, created_at=t.created_at)

@app.get("/api/threads", response_model=List[ThreadOut])
def list_threads(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.execute(select(Thread).where(Thread.org_slug == user.org_slug).order_by(desc(Thread.created_at))).scalars().all()
    return [ThreadOut(id=t.id, title=t.title, created_at=t.created_at) for t in rows]

@app.get("/api/threads/{thread_id}/messages", response_model=List[MessageOut])
def list_messages(thread_id: str, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.execute(select(Message).where(Message.org_slug == user.org_slug, Message.thread_id == thread_id).order_by(Message.created_at)).scalars().all()
    return [MessageOut(id=m.id, role=m.role, content=m.content, created_at=m.created_at) for m in rows]

def append_message(db: Session, org_slug: str, thread_id: str, role: str, content: str):
    m = Message(id=new_id(), org_slug=org_slug, thread_id=thread_id, role=role, content=content, created_at=int(time.time()))
    db.add(m); db.commit()
    return m

# ---------- Files + Index ----------
@app.post("/api/files", response_model=FileOut)
async def upload_file(
    request: Request,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(current_user),
):
    rid = getattr(request.state, "request_id", "")
    filename = safe_filename(file.filename or "upload")
    validate_upload(filename, file.content_type)

    content = await file.read()
    if len(content) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"Arquivo excede {MAX_UPLOAD_MB}MB")

    # P1: magic bytes validation
    lower = filename.lower()
    if lower.endswith(".pdf") and not is_pdf(content):
        raise HTTPException(status_code=415, detail="PDF inválido (magic bytes)")
    if lower.endswith(".docx") and not is_docx(content):
        raise HTTPException(status_code=415, detail="DOCX inválido (magic bytes)")
    if (lower.endswith(".txt") or lower.endswith(".md")) and not is_text(content):
        raise HTTPException(status_code=415, detail="Texto inválido (encoding)")

    f = DbFile(
        id=new_id(), org_slug=user.org_slug, filename=filename,
        mime_type=file.content_type, bytes=len(content),
        created_at=int(time.time()),
    )
    db.add(f); db.commit()
    audit(db, user.org_slug, user.id, "file.upload", request_id=rid, path="/api/files", status_code=200, meta={"file_id": f.id, "filename": f.filename, "bytes": f.bytes})

    # Extract + chunk + embed + store
    try:
        require_openai()
        text = extract_text_from_upload(f.filename, content)
        chunks = chunk_text(text)
        if chunks:
            vecs = embed(chunks)
            for idx, (ch, vec) in enumerate(zip(chunks, vecs)):
                db.add(Chunk(
                    id=new_id(), org_slug=user.org_slug, file_id=f.id,
                    chunk_index=idx, text=ch, embedding=vec, created_at=int(time.time())
                ))
            db.commit()
            audit(db, user.org_slug, user.id, "rag.index", request_id=rid, path="/api/files", status_code=200, meta={"file_id": f.id, "chunks": len(chunks)})
    except Exception as e:
        audit(db, user.org_slug, user.id, "rag.index_failed", request_id=rid, path="/api/files", status_code=500, meta={"file_id": f.id, "error": str(e)})

    return FileOut(id=f.id, filename=f.filename, bytes=f.bytes, created_at=f.created_at)

@app.get("/api/files", response_model=List[FileOut])
def list_files(db: Session = Depends(get_db), user: User = Depends(current_user)):
    rows = db.execute(select(DbFile).where(DbFile.org_slug == user.org_slug).order_by(desc(DbFile.created_at))).scalars().all()
    return [FileOut(id=f.id, filename=f.filename, bytes=f.bytes, created_at=f.created_at) for f in rows]

def retrieve(db: Session, org_slug: str, query: str, top_k: int):
    if top_k <= 0:
        return []
    require_openai()
    qvec = embed([query])[0]
    stmt = (
        select(Chunk, (Chunk.embedding.cosine_distance(qvec)).label("dist"))
        .where(Chunk.org_slug == org_slug)
        .order_by("dist")
        .limit(top_k)
    )
    return db.execute(stmt).all()

def build_prompt_with_context(db: Session, org_slug: str, thread_id: str, user_message: str, top_k: int):
    hist = db.execute(
        select(Message).where(Message.org_slug == org_slug, Message.thread_id == thread_id)
        .order_by(desc(Message.created_at)).limit(20)
    ).scalars().all()
    hist = list(reversed(hist))

    rows = retrieve(db, org_slug, user_message, top_k=top_k)
    citations: List[Citation] = []
    ctx_parts = []
    for (chunk, dist) in rows:
        file_row = db.execute(select(DbFile).where(DbFile.org_slug == org_slug, DbFile.id == chunk.file_id)).scalar_one_or_none()
        score = float(1.0 - float(dist))
        cit = Citation(
            file_id=chunk.file_id,
            filename=(file_row.filename if file_row else "unknown"),
            chunk_id=chunk.id,
            score=score,
            snippet=snippet(chunk.text),
        )
        citations.append(cit)
        ctx_parts.append(f"[{cit.filename} | chunk={cit.chunk_id} | score={cit.score:.3f}]\n{chunk.text}")

    system = (
        "Você é o Orkio (assistente GPT-like) com RAG. "
        "Use o CONTEXTO quando for relevante. "
        "Quando usar informações do contexto, cite entre colchetes o filename e chunk_id. "
        "Se o contexto não ajudar, responda normalmente."
    )
    msgs = [{"role":"system","content":system}]
    if ctx_parts:
        msgs.append({"role":"system","content":"CONTEXTO (RAG):\n\n" + "\n\n".join(ctx_parts)})
    for m in hist:
        if m.role in ("user","assistant"):
            msgs.append({"role": m.role, "content": m.content})
    msgs.append({"role":"user","content": user_message})
    return msgs, citations

# ---------- Chat (stream) ----------
@app.post("/api/chat/stream")
def chat_stream(body: ChatIn, request: Request, db: Session = Depends(get_db), user: User = Depends(current_user)):
    rid = getattr(request.state, "request_id", "")
    start = time.time()
    enforce_rate_limit(request, user.id, user.org_slug)

    # P0/P1: guardrails: trim + redact (no raw payload logged)
    msg = enforce_prompt_limits(body.message)
    msg, red = redact_pii(msg)

    append_message(db, user.org_slug, body.thread_id, "user", msg)
    audit(db, user.org_slug, user.id, "chat.user", request_id=rid, path="/api/chat/stream", status_code=200, meta={"thread_id": body.thread_id, "redactions": red})

    require_openai()
    msgs, citations = build_prompt_with_context(db, user.org_slug, body.thread_id, msg, body.top_k)

    # metrics: hashed org label
    o = org_hash(user.org_slug)
    LLM_CALLS.labels(org=o, model=OPENAI_MODEL).inc()

    def sse():
        acc: List[str] = []
        last_send = time.time()
        # initial keepalive to establish stream
        yield ":keepalive\n\n"
        try:
            def _start_stream():
                return client.chat.completions.create(model=OPENAI_MODEL, messages=msgs, stream=True)
            stream = call_with_retry(_start_stream)
            for chunk in stream:
                delta = chunk.choices[0].delta if chunk.choices else None
                if delta and delta.content:
                    acc.append(delta.content)
                    yield f"data: {json.dumps({'delta': delta.content})}\n\n"
                # heartbeat every SSE_HEARTBEAT_SECS
                if time.time() - last_send > SSE_HEARTBEAT_SECS:
                    yield ":keepalive\n\n"
                    last_send = time.time()
        except Exception as e:
            yield f"data: {json.dumps({'error': str(e), 'request_id': rid})}\n\n"
            return

        full = "".join(acc)
        append_message(db, user.org_slug, body.thread_id, "assistant", full)
        audit(db, user.org_slug, user.id, "chat.assistant", request_id=rid, path="/api/chat/stream", status_code=200, meta={"thread_id": body.thread_id, "chars": len(full)})

        done = ChatDone(citations=citations, thread_id=body.thread_id, request_id=rid)
        yield f"data: {done.model_dump_json()}\n\n"

    return StreamingResponse(sse(), media_type="text/event-stream", headers={"X-Request-Id": rid, "Cache-Control": "no-cache"})

# ---------- Admin ----------
@app.get("/api/admin/stats")
def admin_stats(
    request: Request,
    x_admin_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    rid = getattr(request.state, "request_id", "")
    require_admin(x_admin_key)

    orgs = db.execute(select(User.org_slug, func.count(User.id)).group_by(User.org_slug)).all()
    threads = db.execute(select(Thread.org_slug, func.count(Thread.id)).group_by(Thread.org_slug)).all()
    files = db.execute(select(DbFile.org_slug, func.count(DbFile.id)).group_by(DbFile.org_slug)).all()
    chunks = db.execute(select(Chunk.org_slug, func.count(Chunk.id)).group_by(Chunk.org_slug)).all()

    audit(db, "admin", None, "admin.stats", request_id=rid, path="/api/admin/stats", status_code=200)
    return {
        "users_by_org": {o: n for (o, n) in orgs},
        "threads_by_org": {o: n for (o, n) in threads},
        "files_by_org": {o: n for (o, n) in files},
        "chunks_by_org": {o: n for (o, n) in chunks},
        "version": APP_VERSION,
    }

@app.get("/api/admin/db/status")
def admin_db_status(
    request: Request,
    x_admin_key: Optional[str] = Header(default=None),
    db: Session = Depends(get_db),
):
    """Operational DB diagnostics.
    Returns which core tables exist and whether pgvector/type 'vector' is available.
    """
    rid = getattr(request.state, "request_id", "")
    require_admin(x_admin_key)

    # table existence
    rows = db.execute(
        sa.text(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
            ORDER BY table_name
            """
        )
    ).all()
    tables = [r[0] for r in rows]

    # pgvector availability
    has_vector = False
    try:
        has_vector = bool(db.execute(sa.text("SELECT 1 FROM pg_type WHERE typname='vector' LIMIT 1")).fetchone())
    except Exception:
        has_vector = False

    return {
        "ok": True,
        "request_id": rid,
        "tables": tables,
        "has_pgvector": has_vector,
    }

@app.get("/api/admin/audit")
def admin_audit(
    request: Request,
    x_admin_key: Optional[str] = Header(default=None),
    limit: int = 100,
    db: Session = Depends(get_db),
):
    rid = getattr(request.state, "request_id", "")
    require_admin(x_admin_key)

    rows = db.execute(select(AuditLog).order_by(desc(AuditLog.created_at)).limit(min(limit, 500))).scalars().all()
    audit(db, "admin", None, "admin.audit", request_id=rid, path="/api/admin/audit", status_code=200, meta={"limit": limit})
    return [{
        "id": a.id, "org_slug": a.org_slug, "user_id": a.user_id, "action": a.action,
        "request_id": a.request_id, "path": a.path, "status_code": a.status_code,
        "latency_ms": a.latency_ms, "meta": a.meta, "created_at": a.created_at
    } for a in rows]
