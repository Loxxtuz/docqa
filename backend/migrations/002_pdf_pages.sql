BEGIN;

ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS parse_status text NOT NULL DEFAULT 'not_parsed'
        CHECK (parse_status IN ('not_parsed', 'parsed', 'no_text', 'failed')),
    ADD COLUMN IF NOT EXISTS parse_error text,
    ADD COLUMN IF NOT EXISTS page_count integer CHECK (page_count > 0);

CREATE TABLE IF NOT EXISTS document_pages (
    document_id uuid NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_number integer NOT NULL CHECK (page_number > 0),
    text text NOT NULL,
    PRIMARY KEY (document_id, page_number)
);

COMMIT;
