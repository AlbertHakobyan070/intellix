-- 0047_inbox_drop.sql (M4b Revision 8): the gateway learns which drop files were used, and nothing else of core.commands.
CREATE VIEW core.inbox_drop_used AS
  SELECT payload->>'inbox_path' AS inbox_path, (payload->>'size_bytes')::bigint AS size_bytes,
         (payload->>'drop_mtime_ns')::bigint AS mtime_ns
  FROM core.commands
  WHERE kind = 'ingest' AND payload->>'source' = 'drop' AND status <> 'rejected';
GRANT SELECT ON core.inbox_drop_used TO dsa_gateway;
