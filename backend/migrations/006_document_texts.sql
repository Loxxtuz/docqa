CREATE TABLE IF NOT EXISTS document_texts (
    document_id uuid PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    encoding text NOT NULL,
    text text NOT NULL,
    line_count integer NOT NULL CHECK (line_count >= 0)
);
