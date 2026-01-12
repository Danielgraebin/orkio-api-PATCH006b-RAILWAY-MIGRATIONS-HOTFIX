from __future__ import annotations
import os, time
from collections import deque, defaultdict
from fastapi import HTTPException, Request

RPM = int(os.getenv("RATE_LIMIT_RPM", "60"))
WINDOW = 60.0

_buckets = defaultdict(lambda: deque())

def _key(request: Request, user_id: str | None, org: str | None) -> str:
    ip = request.client.host if request.client else "unknown"
    return f"{org or 'noorg'}|{user_id or 'anon'}|{ip}"

def enforce_rate_limit(request: Request, user_id: str | None, org: str | None):
    if RPM <= 0:
        return
    k = _key(request, user_id, org)
    q = _buckets[k]
    now = time.time()
    while q and (now - q[0]) > WINDOW:
        q.popleft()
    if len(q) >= RPM:
        raise HTTPException(status_code=429, detail="Rate limit excedido")
    q.append(now)
