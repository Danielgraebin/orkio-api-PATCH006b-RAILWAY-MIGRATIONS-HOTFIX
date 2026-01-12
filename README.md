# Orkio API (PATCH 005a) — Enterprise Hardened

Hardening on top of PATCH 005:

## P0
- Fail-fast if `JWT_SECRET` is missing/placeholder (non-dev)
- CORS hardening: no `*` in production; explicit allowlist required
- SSE keepalive + proper SSE headers
- Structured JSON logs without PII payloads

## P1
- PBKDF2 iterations raised to 600k
- Upload: extension + MIME + **magic-bytes** verification
- OpenAI: retry w/ exponential backoff + jitter (embeddings + streaming)
- SQLAlchemy engine: explicit pool + timeouts
- Metrics: org label hashed to avoid high cardinality

## Endpoints
- Health: `GET /api/health`
- Metrics (Prometheus): `GET /api/metrics`
- Chat stream (SSE): `POST /api/chat/stream`
- Upload+index: `POST /api/files`

## Admin (enterprise)
- `GET /api/admin/stats` with header `X-Admin-Key: <ADMIN_API_KEY>`
- `GET /api/admin/audit` with header `X-Admin-Key: <ADMIN_API_KEY>`
