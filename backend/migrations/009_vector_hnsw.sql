BEGIN;
CREATE INDEX IF NOT EXISTS chunk_embeddings_cosine_hnsw
    ON chunk_embeddings USING hnsw (embedding public.vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);
-- 按完整编号比较，避免实验一与实验十一、实验一百相混。
CREATE OR REPLACE FUNCTION docqa_numbered_refs(body text, context jsonb)
RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE BEGIN ATOMIC
    WITH source AS (
        SELECT normalize(body || E'\n' || coalesce(string_agg(item->>'text', E'\n'), ''), NFKC) AS content
        FROM jsonb_array_elements(context) AS item
    )
    SELECT ARRAY(SELECT DISTINCT regexp_replace(ref[1], '[[:space:]]+', '', 'g') COLLATE "C"
                 FROM source, regexp_matches(content COLLATE "C",
                     '(?:第[[:space:]]*[零〇一二三四五六七八九十百千万0-9]+[[:space:]]*[章节条步]|(?:实验|步骤)[[:space:]]*[零〇一二三四五六七八九十百千万0-9]+)', 'g') AS ref
                 ORDER BY 1);
END;
COMMIT;
