"""One-time full copy of the local SQLite database into an empty cloud Postgres.

The incremental push (push.py) only sends records changed since the last push,
and only scored connections, so it can't populate a fresh cloud database.
Run this once when pointing CLOUD_DB_URL at a new database, then let the daily
pipeline's push/pull keep it current.
"""

import logging
from datetime import datetime

from sqlalchemy import JSON, func, insert, select, text
from sqlmodel import Session, SQLModel

from src.database import models  # noqa: F401  (registers tables)
from src.database.engine import init_db
from src.database.models import SyncMetadata
from src.sync.engines import get_cloud_engine, get_local_engine

logger = logging.getLogger(__name__)

# OAuth tokens stay local only, same as push.py
SKIP_TABLES = {"gmail_credentials"}
CHUNK_SIZE = 500

# Same index and function as supabase/migrations/20260518000000_semantic_search.sql
SEMANTIC_SEARCH_SQL = [
    """
    ALTER TABLE connections
      ALTER COLUMN profile_embedding TYPE vector(1536)
      USING profile_embedding::vector
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_connections_embedding
      ON connections
      USING hnsw (profile_embedding vector_cosine_ops)
      WITH (m = 16, ef_construction = 64)
    """,
    """
    CREATE OR REPLACE FUNCTION semantic_search(
      query_embedding vector(1536),
      match_limit int DEFAULT 20,
      similarity_threshold float DEFAULT 0.3
    )
    RETURNS TABLE (
      "id" text, "name" text, "current_role" text, "current_company" text,
      "enriched_industry" text, "enriched_city" text, "enriched_headline" text,
      "enriched_seniority" text, "enriched_school" text, "profile_text" text,
      "reconnect_score" double precision, "similarity" double precision
    )
    LANGUAGE plpgsql
    AS $$
    BEGIN
      RETURN QUERY
      SELECT
        c.id::text, c.name::text, c.current_role::text, c.current_company::text,
        c.enriched_industry::text, c.enriched_city::text, c.enriched_headline::text,
        c.enriched_seniority::text, c.enriched_school::text, c.profile_text::text,
        c.reconnect_score::double precision,
        (1 - (c.profile_embedding <=> query_embedding))::double precision AS similarity
      FROM connections c
      WHERE c.profile_embedding IS NOT NULL
        AND (c.user_priority IS NULL OR c.user_priority != 'never')
        AND 1 - (c.profile_embedding <=> query_embedding) > similarity_threshold
      ORDER BY c.profile_embedding <=> query_embedding
      LIMIT match_limit;
    END;
    $$
    """,
]


def bootstrap_cloud() -> dict[str, int]:
    """Copy every local table (except gmail_credentials) into the cloud DB.

    Refuses to run if any cloud table already has rows.

    Returns:
        Dict of table name -> rows copied.
    """
    local_engine = get_local_engine()
    cloud_engine = get_cloud_engine()

    with cloud_engine.begin() as conn:
        has_vector = conn.execute(
            text("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
        ).scalar()
        if has_vector:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))

    init_db(target_engine=cloud_engine)

    tables = [t for t in SQLModel.metadata.sorted_tables if t.name not in SKIP_TABLES]
    copied: dict[str, int] = {}

    with local_engine.connect() as src, cloud_engine.begin() as dst:
        for table in tables:
            existing = dst.execute(select(func.count()).select_from(table)).scalar()
            if existing:
                raise RuntimeError(
                    f"Cloud table {table.name} already has {existing} rows. "
                    "Bootstrap only fills an empty database; use `reconnect sync push`."
                )

        for table in tables:
            rows = [dict(r) for r in src.execute(select(table)).mappings()]
            for i in range(0, len(rows), CHUNK_SIZE):
                dst.execute(insert(table), rows[i : i + CHUNK_SIZE])
            copied[table.name] = len(rows)
            logger.info("Copied %d rows into %s", len(rows), table.name)

            # Python None in a JSON column is written as JSON 'null'; store SQL NULL.
            for col in table.columns:
                if isinstance(col.type, JSON):
                    dst.execute(
                        text(f'UPDATE {table.name} SET "{col.name}" = NULL '
                             f"WHERE \"{col.name}\"::text = 'null'")
                    )

            # Keep serial sequences ahead of the ids we just copied.
            pk_cols = list(table.primary_key.columns)
            if rows and len(pk_cols) == 1 and isinstance(rows[0].get(pk_cols[0].name), int):
                pk = pk_cols[0].name
                dst.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{table.name}', '{pk}'), "
                        f"(SELECT max({pk}) FROM {table.name}))"
                    )
                )

        if has_vector:
            for stmt in SEMANTIC_SEARCH_SQL:
                dst.execute(text(stmt))

    # The cloud now matches local, so the next incremental push starts from here.
    with Session(local_engine, expire_on_commit=False) as session:
        meta = session.get(SyncMetadata, 1) or SyncMetadata(id=1)
        meta.last_push_at = datetime.utcnow()
        meta.last_push_connections = copied.get("connections", 0)
        meta.last_push_queue_items = copied.get("outreach_queue", 0)
        session.add(meta)
        session.commit()

    return copied
