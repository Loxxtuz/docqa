BEGIN;

ALTER TABLE documents ADD COLUMN IF NOT EXISTS chunk_version integer;

CREATE TABLE IF NOT EXISTS document_chunks (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    chunk_number integer NOT NULL CHECK (chunk_number > 0),
    kind text NOT NULL CHECK (kind IN ('text', 'table')),
    text text NOT NULL,
    sources jsonb NOT NULL,
    UNIQUE (document_id, chunk_number)
);

COMMIT;
