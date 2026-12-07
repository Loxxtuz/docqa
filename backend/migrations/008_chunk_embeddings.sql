BEGIN;
CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE IF NOT EXISTS chunk_embeddings (
    chunk_id uuid PRIMARY KEY REFERENCES document_chunks(id) ON DELETE CASCADE,
    model_key text NOT NULL,
    embedding public.vector(512) NOT NULL
);

-- 正常重分片会替换片段 ID。原地修订正文或标题时，也要使旧向量失效。
CREATE OR REPLACE FUNCTION docqa_invalidate_embedding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM chunk_embeddings WHERE chunk_id = NEW.id;
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER invalidate_embedding AFTER UPDATE OF text, context ON document_chunks
    FOR EACH ROW WHEN (OLD.text IS DISTINCT FROM NEW.text OR OLD.context IS DISTINCT FROM NEW.context)
    EXECUTE FUNCTION docqa_invalidate_embedding();
COMMIT;
