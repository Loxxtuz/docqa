BEGIN;

CREATE TABLE IF NOT EXISTS knowledge_bases (
    id uuid PRIMARY KEY,
    owner_id text NOT NULL,
    name text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS documents (
    id uuid PRIMARY KEY,
    knowledge_base_id uuid NOT NULL REFERENCES knowledge_bases(id),
    original_name text NOT NULL,
    filename text NOT NULL,
    media_type text NOT NULL,
    size_bytes integer NOT NULL CHECK (size_bytes > 0),
    sha256 text NOT NULL,
    content bytea NOT NULL,
    upload_key text,
    uploaded_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (knowledge_base_id, upload_key)
);

COMMIT;
