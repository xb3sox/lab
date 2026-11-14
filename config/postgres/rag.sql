-- RAG vector store (pgvector) for the content factory. Idempotent: safe to run repeatedly.
-- Apply: docker exec -i postgres psql -U postgres -d factory -v ON_ERROR_STOP=1 < config/postgres/rag.sql
-- Requires the pgvector image (pgvector/pgvector, pinned in compose/core/compose.yaml).
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_chunks (
  id          BIGSERIAL PRIMARY KEY,
  source_url  TEXT NOT NULL,
  content     TEXT NOT NULL,
  embedding   vector(1024) NOT NULL,          -- qwen3-embedding:0.6b via LiteLLM model "embed"
  created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS rag_chunks_emb_idx ON rag_chunks USING hnsw (embedding vector_cosine_ops);

-- The application role needs its own grants: objects created by postgres are not writable by factory.
GRANT SELECT, INSERT, DELETE ON rag_chunks TO factory;  -- no UPDATE: re-ingest is delete+insert
GRANT USAGE, SELECT ON SEQUENCE rag_chunks_id_seq TO factory;
