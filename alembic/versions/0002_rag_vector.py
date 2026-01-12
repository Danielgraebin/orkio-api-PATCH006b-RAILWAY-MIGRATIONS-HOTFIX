"""rag vector (optional pgvector)

Revision ID: 0002_rag_vector
Revises: 0001_init
Create Date: 2026-01-11
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

# Import pgvector type only if library is available.
try:
    from pgvector.sqlalchemy import Vector  # type: ignore
except Exception:  # pragma: no cover
    Vector = None  # type: ignore

revision = "0002_rag_vector"
down_revision = "0001_init"
branch_labels = None
depends_on = None


def _has_pgvector_type(conn) -> bool:
    """Detect whether Postgres has the 'vector' type (pgvector installed)."""
    try:
        r = conn.execute(text("SELECT 1 FROM pg_type WHERE typname = 'vector' LIMIT 1")).fetchone()
        return bool(r)
    except Exception:
        return False


def upgrade():
    conn = op.get_bind()

    # IMPORTANT:
    # Do NOT attempt CREATE EXTENSION here. On some managed Postgres (incl. Railway),
    # failing CREATE EXTENSION aborts the transaction; Alembic then fails when it tries
    # to update alembic_version. We only detect presence and skip if unavailable.
    if Vector is None or not _has_pgvector_type(conn):
        return

    op.create_table(
        "chunks",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("org_slug", sa.String(), index=True, nullable=False),
        sa.Column("file_id", sa.String(), index=True, nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=False),
        sa.Column("created_at", sa.BigInteger(), nullable=False),
    )
    op.create_index("ix_chunks_file_org", "chunks", ["org_slug", "file_id"])


def downgrade():
    # Downgrade should be safe even if chunks was never created.
    try:
        op.drop_index("ix_chunks_file_org", table_name="chunks")
    except Exception:
        pass
    try:
        op.drop_table("chunks")
    except Exception:
        pass
