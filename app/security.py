from __future__ import annotations

import os
import time
import uuid
import hmac
import hashlib
from typing import Any, Dict, Optional

import jwt
from fastapi import HTTPException, Header

JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXPIRES_IN = int(os.getenv("JWT_EXPIRES_IN", "3600"))
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "")

PBKDF2_ITERS = int(os.getenv("PBKDF2_ITERS", "600000"))


def _clean_env(val: str) -> str:
    v = (val or "").strip()
    if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
        v = v[1:-1].strip()
    return v.replace("\r", "").replace("\n", "").strip()


def assert_jwt_secret_or_fail(app_env: str):
    # P0: fail-fast outside development if secret missing/placeholder
    if (app_env or "").lower() in ("development", "dev", "local"):
        return

    placeholders = {
        "CHANGE_ME_SUPER_SECRET_KEY",
        "CHANGE_ME_TO_A_LONG_RANDOM_SECRET",
        "CHANGE_ME",
        "",
    }

    if _clean_env(JWT_SECRET) in placeholders:
        raise RuntimeError("JWT_SECRET ausente/placeholder. Configure JWT_SECRET para produção.")


def new_id() -> str:
    return uuid.uuid4().hex


def _salt_bytes(salt: str) -> bytes:
    s = _clean_env(salt)
    # Prefer hex when possible (main.py uses uuid hex)
    try:
        if len(s) % 2 == 0:
            return bytes.fromhex(s)
    except Exception:
        pass
    return s.encode("utf-8")


def _pbkdf2_sha256(password: str, salt_b: bytes, iters: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt_b, iters)


def hash_password(password: str, salt: str) -> str:
    if not password or len(password) < 8:
        raise HTTPException(status_code=400, detail="Senha muito curta (mínimo 8).")
    salt_b = _salt_bytes(salt)
    dk = _pbkdf2_sha256(password, salt_b, PBKDF2_ITERS)
    # Store salt as provided string to match DB model; hash is hex
    return f"pbkdf2_sha256${PBKDF2_ITERS}${_clean_env(salt)}${dk.hex()}"


def verify_password(password: str, salt: str, stored: str) -> bool:
    try:
        algo, iters_s, salt_stored, dk_hex = (stored or "").split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        iters = int(iters_s)
        # Prefer stored salt; fall back to column salt
        salt_use = salt_stored or _clean_env(salt)
        salt_b = _salt_bytes(salt_use)
        expected = bytes.fromhex(dk_hex)
        candidate = _pbkdf2_sha256(password, salt_b, iters)
        return hmac.compare_digest(candidate, expected)
    except Exception:
        return False


def bearer(authorization: Optional[str]) -> str:
    if not authorization:
        raise HTTPException(status_code=401, detail="Não autenticado")
    parts = authorization.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Authorization inválido")
    token = parts[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Token ausente")
    return token


def issue_token(user_id: str, org_slug: str) -> str:
    now = int(time.time())
    payload: Dict[str, Any] = {
        "sub": user_id,
        "org": org_slug,
        "iat": now,
        "exp": now + JWT_EXPIRES_IN,
    }
    return jwt.encode(payload, _clean_env(JWT_SECRET), algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> Dict[str, Any]:
    try:
        return jwt.decode(token, _clean_env(JWT_SECRET), algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expirado.")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Token inválido.")


def require_admin(x_admin_key: Optional[str] = Header(default=None, alias="X-Admin-Key")) -> bool:
    if not ADMIN_API_KEY:
        raise HTTPException(status_code=403, detail="Admin desabilitado (ADMIN_API_KEY ausente).")
    if not x_admin_key or _clean_env(x_admin_key) != _clean_env(ADMIN_API_KEY):
        raise HTTPException(status_code=403, detail="Admin key inválida.")
    return True
