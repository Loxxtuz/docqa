BEGIN;

ALTER TABLE documents ADD COLUMN IF NOT EXISTS parser_version integer;
ALTER TABLE document_pages ADD COLUMN IF NOT EXISTS blocks jsonb NOT NULL DEFAULT '[]'::jsonb;

COMMIT;
