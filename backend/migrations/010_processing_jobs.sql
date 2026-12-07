BEGIN;

ALTER TABLE documents ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 0;
UPDATE documents SET revision = 1 WHERE revision = 0 AND parse_status IN ('parsed', 'no_text');

ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1;
ALTER TABLE document_pages DROP CONSTRAINT IF EXISTS document_pages_pkey;
ALTER TABLE document_pages ADD PRIMARY KEY (document_id, revision, page_number);
ALTER TABLE document_texts ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1;
ALTER TABLE document_texts DROP CONSTRAINT IF EXISTS document_texts_pkey;
ALTER TABLE document_texts ADD PRIMARY KEY (document_id, revision);
ALTER TABLE document_chunks ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1;
ALTER TABLE document_chunks DROP CONSTRAINT IF EXISTS document_chunks_document_id_chunk_number_key;
CREATE UNIQUE INDEX IF NOT EXISTS document_chunks_revision_number
    ON document_chunks(document_id, revision, chunk_number);

CREATE TABLE IF NOT EXISTS processing_jobs (
    id uuid PRIMARY KEY,
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('upload', 'parse', 'reindex')),
    encoding text,
    force boolean NOT NULL DEFAULT false,
    status text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','running','succeeded','failed')),
    stage text NOT NULL DEFAULT 'queued',
    progress integer NOT NULL DEFAULT 0 CHECK (progress BETWEEN 0 AND 100),
    vectors_written integer,
    attempts integer NOT NULL DEFAULT 0,
    error text,
    revision integer,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS processing_jobs_active ON processing_jobs(document_id)
    WHERE status IN ('queued','running');
CREATE INDEX IF NOT EXISTS processing_jobs_document ON processing_jobs(document_id,created_at);
COMMIT;
