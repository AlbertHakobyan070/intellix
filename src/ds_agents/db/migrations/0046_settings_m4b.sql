-- 0046_settings_m4b.sql (M4b §10): seeds, never overwrites an owner's value. The filter's numbers are FILTER_V1 (M4a-D20).
INSERT INTO core.settings (key, value, updated_by) VALUES
  ('sandbox.queued_notice_s', '600'::jsonb, 'migration:0046'), ('sandbox.poll_s', '2'::jsonb, 'migration:0046'),
  ('profile.pii_sample_rows', '200'::jsonb, 'migration:0046'), ('publish.poll_s', '10'::jsonb, 'migration:0046'),
  ('t1.result_documents_max', '5'::jsonb, 'migration:0046'), ('t1.result_text_chars', '1500'::jsonb, 'migration:0046'),
  ('t1.none_timeout_s', '3600'::jsonb, 'migration:0046')
ON CONFLICT (key) DO NOTHING;
