-- 0012_chat_project.sql (M2a): the project runs from chat belong to when they name none (docs/contracts/M2a.md §3.3).
-- 'redacted': no raw rows ever enter a prompt (CONSENSUS D17); the owner may change it. ON CONFLICT keeps an owner's edit.

INSERT INTO core.projects (id, title, goal, data_policy)
VALUES ('chat', 'Chat', 'Questions and requests sent in Telegram without a project', 'redacted')
ON CONFLICT (id) DO NOTHING;

INSERT INTO core.settings (key, value, updated_by)
VALUES ('projects.default', '"chat"'::jsonb, 'migration:0012')
ON CONFLICT (key) DO NOTHING;
