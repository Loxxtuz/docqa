BEGIN;

CREATE TABLE IF NOT EXISTS document_docx (
    document_id uuid NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    revision integer NOT NULL DEFAULT 1,
    block_count integer NOT NULL DEFAULT 0 CHECK (block_count >= 0),
    payload jsonb NOT NULL,
    PRIMARY KEY (document_id, revision)
);

COMMIT;
