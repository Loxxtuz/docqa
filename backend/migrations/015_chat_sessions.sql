BEGIN;

CREATE TABLE IF NOT EXISTS chat_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_id text NOT NULL,
    knowledge_base_id uuid NOT NULL REFERENCES knowledge_bases (id) ON DELETE CASCADE,
    title text NOT NULL DEFAULT '',
    description text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS chat_sessions_owner_updated_idx
    ON chat_sessions (owner_id, updated_at DESC, id);
CREATE INDEX IF NOT EXISTS chat_sessions_owner_kb_updated_idx
    ON chat_sessions (owner_id, knowledge_base_id, updated_at DESC, id);

CREATE TABLE IF NOT EXISTS chat_messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id uuid NOT NULL REFERENCES chat_sessions (id) ON DELETE CASCADE,
    request_id text,
    sequence integer NOT NULL CHECK (sequence > 0),
    role text NOT NULL CHECK (role IN ('user', 'assistant')),
    content text NOT NULL,
    status text NOT NULL DEFAULT 'completed'
        CHECK (status IN ('completed', 'answered', 'insufficient_evidence', 'failed')),
    retrieval_status text CHECK (retrieval_status IN ('hit', 'empty', 'failed')),
    evidence_count integer NOT NULL DEFAULT 0 CHECK (evidence_count >= 0),
    latency_ms integer CHECK (latency_ms >= 0),
    error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (session_id, sequence),
    UNIQUE (session_id, request_id, role)
);

CREATE INDEX IF NOT EXISTS chat_messages_session_seq_idx
    ON chat_messages (session_id, sequence);
CREATE INDEX IF NOT EXISTS chat_messages_created_at_idx
    ON chat_messages (created_at);

CREATE TABLE IF NOT EXISTS message_citations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id uuid NOT NULL REFERENCES chat_messages (id) ON DELETE CASCADE,
    citation_number integer NOT NULL CHECK (citation_number > 0),
    document_id uuid REFERENCES documents (id) ON DELETE SET NULL,
    chunk_id uuid REFERENCES document_chunks (id) ON DELETE SET NULL,
    revision integer NOT NULL CHECK (revision > 0),
    filename text NOT NULL,
    chunk_number integer NOT NULL CHECK (chunk_number > 0),
    kind text NOT NULL CHECK (kind IN ('text', 'table')),
    quote text NOT NULL,
    quote_sources jsonb NOT NULL DEFAULT '[]'::jsonb,
    chunk_sources jsonb NOT NULL DEFAULT '[]'::jsonb,
    context jsonb NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (message_id, citation_number)
);

CREATE INDEX IF NOT EXISTS message_citations_message_idx
    ON message_citations (message_id, citation_number);

COMMIT;
