BEGIN;

-- 中文连续字符按相邻双字拆词。索引额外保存单字，供单字查询使用。
CREATE OR REPLACE FUNCTION docqa_keyword_terms(value text, include_single boolean)
RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE BEGIN ATOMIC
    WITH runs AS (
        SELECT part[1] AS word
        FROM regexp_matches(lower(normalize(value, NFKC) COLLATE "C"),
             '[㐀-䶿一-鿿]+|[a-z0-9]+(?:[-._][a-z0-9]+)*', 'g') AS part
    ), terms AS (
        SELECT word AS term FROM runs WHERE word ~ '^[a-z0-9]' AND length(word) <= 256
        UNION ALL
        SELECT substr(word, pos, width)
        FROM runs
        CROSS JOIN (VALUES (1), (2)) AS sizes(width)
        CROSS JOIN LATERAL generate_series(1, length(word) - width + 1) AS positions(pos)
        WHERE word !~ '^[a-z0-9]' AND (width = 2 OR include_single OR length(word) = 1)
    )
    SELECT ARRAY(SELECT DISTINCT term COLLATE "C" FROM terms ORDER BY 1);
END;

CREATE OR REPLACE FUNCTION docqa_chunk_terms(body text, context jsonb)
RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE BEGIN ATOMIC
    SELECT docqa_keyword_terms(body || E'\n' || coalesce(string_agg(item->>'text', E'\n'), ''), true)
    FROM jsonb_array_elements(context) AS item;
END;

ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS keyword_terms text[]
    GENERATED ALWAYS AS (docqa_chunk_terms(text, context)) STORED;
CREATE INDEX IF NOT EXISTS document_chunks_keyword_gin ON document_chunks USING gin(keyword_terms);

COMMIT;
