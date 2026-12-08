BEGIN;

CREATE TABLE IF NOT EXISTS chunk_embeddings_maas (
    chunk_id uuid PRIMARY KEY REFERENCES document_chunks(id) ON DELETE CASCADE,
    model_key text NOT NULL,
    input_digest bytea CHECK (octet_length(input_digest) = 32),
    embedding public.vector(1024) NOT NULL
);

CREATE INDEX IF NOT EXISTS chunk_embeddings_maas_cosine_hnsw
    ON chunk_embeddings_maas USING hnsw (embedding public.vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
CREATE INDEX IF NOT EXISTS chunk_embeddings_maas_input_lookup
    ON chunk_embeddings_maas(model_key, input_digest, chunk_id) WHERE input_digest IS NOT NULL;

CREATE OR REPLACE FUNCTION docqa_invalidate_maas_embedding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM chunk_embeddings_maas WHERE chunk_id = NEW.id;
    RETURN NEW;
END;
$$;
CREATE OR REPLACE TRIGGER invalidate_maas_embedding AFTER UPDATE OF text, context ON document_chunks
    FOR EACH ROW WHEN (OLD.text IS DISTINCT FROM NEW.text OR OLD.context IS DISTINCT FROM NEW.context)
    EXECUTE FUNCTION docqa_invalidate_maas_embedding();

COMMIT;
