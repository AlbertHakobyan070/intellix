-- 0050_settings_m5a.sql (M5a §12): seeds, never overwrites an owner's value.
INSERT INTO core.settings (key, value, updated_by) VALUES
  ('gates.auto_approve', '{"max_usd": 3.0, "max_level": "L1", "confirmatory": false, "report_auto_window_s": 0}'::jsonb,
   'migration:0050'),
  ('method_choice.timeout_s', '14400'::jsonb, 'migration:0050'),
  ('deviation.timeout_s', '86400'::jsonb, 'migration:0050'),
  ('check_gate.timeout_s', '86400'::jsonb, 'migration:0050')
ON CONFLICT (key) DO NOTHING;
