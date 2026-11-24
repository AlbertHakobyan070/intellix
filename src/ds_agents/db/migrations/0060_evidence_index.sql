-- 0060_evidence_index.sql (M6 W0k; docs/contracts/M6.md §3.8): the index of evidence items, one row per item of a bundle.
CREATE TABLE core.evidence_index (
    bundle_sha256   text NOT NULL CHECK (bundle_sha256 ~ '^[0-9a-f]{64}$'),
    item_id         text NOT NULL CHECK (item_id ~ '^(nx|ar|wb|af|cp|ow|mk)[0-9]{3}$'),
    project_id      text NOT NULL REFERENCES core.projects (id),
    run_id          text NOT NULL REFERENCES core.runs (id),
    step_id         text,
    source_kind     text NOT NULL CHECK (source_kind IN ('noetrix_chunk', 'argus_finding', 'web_page', 'artifact',
                                                         'computation', 'owner', 'model')),
    provenance      text NOT NULL CHECK (provenance IN ('authored', 'source', 'web', 'computed', 'owner', 'model')),
    credibility     real NOT NULL CHECK (credibility >= 0 AND credibility <= 1),
    quote_verified  boolean NOT NULL,
    conflict_group  text,
    conflict_status text CHECK (conflict_status IN ('open', 'resolved')),
    locator         jsonb NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (bundle_sha256, item_id),
    CONSTRAINT evidence_index_conflict_pair CHECK ((conflict_group IS NULL) = (conflict_status IS NULL))
);
CREATE INDEX evidence_index_run ON core.evidence_index (run_id, step_id);
CREATE INDEX evidence_index_open ON core.evidence_index (run_id) WHERE conflict_status = 'open';
INSERT INTO core.ledger_kinds (kind, unit, since) VALUES ('argus_usd', 'usd', 'M6');   -- budget/kinds.d/M6.json
-- §12.2's three settings, in 0050's form: seeds, never overwrites an owner's value.
INSERT INTO core.settings (key, value, updated_by) VALUES
  ('knowledge.noetrix', '{"provider": "noetrix", "vault": "DS_AUA_Toolkit"}'::jsonb, 'migration:0060'),
  ('knowledge.argus', '{"mode": "auto", "by_tier": {"T2": {"length": "medium", "depth": "standard"}, "T3": {"length": "medium", "depth": "standard"}}, "wait_busy_s": 900, "reserve_usd": 1.0}'::jsonb, 'migration:0060'),
  ('knowledge.web', '{"providers": ["ddgs", "arxiv"]}'::jsonb, 'migration:0060')
ON CONFLICT (key) DO NOTHING;
