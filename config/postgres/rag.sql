-- RAG vector store (pgvector) for the content factory. Idempotent: safe to run repeatedly.
-- Apply: docker exec -i postgres psql -U postgres -d factory -v ON_ERROR_STOP=1 < config/postgres/rag.sql
-- Requires the pgvector image (pgvector/pgvector, pinned in compose/core/compose.yaml).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_chunks (
  id          BIGSERIAL PRIMARY KEY,
  source_url  TEXT NOT NULL,
  content     TEXT NOT NULL,
  embedding   vector(1024) NOT NULL,          -- qwen3-embedding:0.6b via LiteLLM model "embed"
  embed_model TEXT,                           -- EMBED_MODEL at insert; search/ask filter on it
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Embedding identity: vectors from two models must never share one search space. The app filters
-- on embed_model = EMBED_MODEL, so an existing table needs the column even if CREATE above is skipped.
ALTER TABLE rag_chunks ADD COLUMN IF NOT EXISTS embed_model TEXT;

CREATE INDEX IF NOT EXISTS rag_chunks_emb_idx ON rag_chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS rag_chunks_model_idx ON rag_chunks (embed_model);

-- The application role needs its own grants: objects created by postgres are not writable by factory.
GRANT SELECT, INSERT, DELETE ON rag_chunks TO factory;  -- no UPDATE: re-ingest is delete+insert
GRANT USAGE, SELECT ON SEQUENCE rag_chunks_id_seq TO factory;

-- Sources the daily crawl ingests (driven by the n8n workflow `rag-daily`).
CREATE TABLE IF NOT EXISTS rag_sources (
  id            SERIAL PRIMARY KEY,
  url           TEXT UNIQUE NOT NULL,
  enabled       BOOLEAN NOT NULL DEFAULT true,
  last_ingested TIMESTAMPTZ,
  last_status   TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON rag_sources TO factory;
GRANT USAGE, SELECT ON SEQUENCE rag_sources_id_seq TO factory;
