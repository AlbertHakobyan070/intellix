-- 0061_memory.sql (M6 W0k; docs/contracts/M6.md §8.2): the librarian's episodes and their full-text index.
CREATE TABLE core.memory_episodes (
    id             text PRIMARY KEY CHECK (id ~ '^ep_[0-9a-f]{26}$'),
    project_id     text NOT NULL REFERENCES core.projects (id),
    run_id         text REFERENCES core.runs (id),
    kind           text NOT NULL CHECK (kind IN ('run_summary', 'decision', 'owner_answer', 'pin')),
    key            text NOT NULL,
    title          text NOT NULL,
    facts          jsonb NOT NULL,
    summary        text,
    summary_status text NOT NULL CHECK (summary_status IN ('ok', 'skipped')),
    refs           jsonb NOT NULL DEFAULT '[]',
    data_policy    text NOT NULL CHECK (data_policy IN ('cloud_ok', 'redacted', 'local_only')),
    created_at     timestamptz NOT NULL DEFAULT now(),
    search         tsvector GENERATED ALWAYS AS (
        to_tsvector('simple', title || ' ' || coalesce(summary, '') || ' ' || facts::text)) STORED,
    CONSTRAINT memory_episodes_summary_status CHECK ((summary IS NULL) = (summary_status = 'skipped'))
);
CREATE INDEX memory_episodes_search ON core.memory_episodes USING gin (search);
CREATE INDEX memory_episodes_project ON core.memory_episodes (project_id, created_at DESC);
