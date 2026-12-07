BEGIN;

-- 已有向量仍可检索，只有能核对编码输入的记录才参与复用。
ALTER TABLE chunk_embeddings ADD COLUMN IF NOT EXISTS input_digest bytea
    CHECK (octet_length(input_digest) = 32);
CREATE INDEX IF NOT EXISTS chunk_embeddings_input_lookup
    ON chunk_embeddings(model_key, input_digest, chunk_id) WHERE input_digest IS NOT NULL;

COMMIT;
