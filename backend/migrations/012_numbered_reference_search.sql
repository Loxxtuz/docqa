BEGIN;

-- 查询和旧片段使用同一套编号规则。小数及带后缀的代码保留为完整词项。
CREATE OR REPLACE FUNCTION docqa_numbered_refs(body text, context jsonb)
RETURNS text[] LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE BEGIN ATOMIC
    WITH source AS (
        SELECT translate(normalize(body || E'\n' || coalesce(string_agg(item->>'text', E'\n'), ''), NFKC),
                         '實驗驟條節兩两萬', '实验骤条节二二万') AS content
        FROM jsonb_array_elements(context) AS item
    )
    SELECT ARRAY(SELECT DISTINCT regexp_replace(ref[1], '[[:space:]]+', '', 'g') COLLATE "C"
                 FROM source, regexp_matches(content COLLATE "C",
                     '(?:第[[:space:]]*[零〇一二三四五六七八九十百千万0-9]+[[:space:]]*[章节条步]|(?:实验|步骤)[[:space:]]*[零〇一二三四五六七八九十百千万0-9]+(?![零〇一二三四五六七八九十百千万a-zA-Z0-9]|[._-][a-zA-Z0-9]))', 'g') AS ref
                 ORDER BY 1);
END;

CREATE INDEX IF NOT EXISTS document_chunks_numbered_refs_gin
    ON document_chunks USING gin (docqa_numbered_refs(text, context));

COMMIT;
