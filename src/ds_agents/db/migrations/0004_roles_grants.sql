-- 0004_roles_grants.sql (M1): service roles and grants (TRD "Database schema", Roles).
-- Roles are cluster-wide: created once per server, NOLOGIN until M2 gives each service its login and password.
-- Creating them needs CREATEROLE (or superuser) once per server; afterwards a CREATEDB-only role can run this file.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'dsa_orchestrator') THEN CREATE ROLE dsa_orchestrator NOLOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'dsa_api') THEN CREATE ROLE dsa_api NOLOGIN; END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'dsa_gateway') THEN CREATE ROLE dsa_gateway NOLOGIN; END IF;
END $$;

REVOKE ALL ON SCHEMA core FROM PUBLIC;
GRANT USAGE ON SCHEMA core TO dsa_orchestrator, dsa_api, dsa_gateway;

-- functions are executable by PUBLIC by default: only the orchestrator calls ours (triggers fire regardless)
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA core FROM PUBLIC;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

-- dsa_orchestrator: all privileges on core, including what later migrations create
GRANT ALL ON ALL TABLES IN SCHEMA core TO dsa_orchestrator;
GRANT ALL ON ALL SEQUENCES IN SCHEMA core TO dsa_orchestrator;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA core TO dsa_orchestrator;
ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT ALL ON TABLES TO dsa_orchestrator;
ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT ALL ON SEQUENCES TO dsa_orchestrator;
ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT EXECUTE ON FUNCTIONS TO dsa_orchestrator;

-- dsa_api: SELECT on core (including later tables); INSERT on commands and sessions; its own heartbeat row
GRANT SELECT ON ALL TABLES IN SCHEMA core TO dsa_api;
ALTER DEFAULT PRIVILEGES IN SCHEMA core GRANT SELECT ON TABLES TO dsa_api;
GRANT INSERT ON core.commands, core.sessions TO dsa_api;
GRANT USAGE ON SEQUENCE core.commands_id_seq TO dsa_api;

-- dsa_gateway: SELECT on runs, events, gates, questions, settings and heartbeats; INSERT on commands;
-- all on tg_messages. Its outbox access (core.outbox_take) arrives with M2's outbox contract.
GRANT SELECT ON core.runs, core.events, core.gates, core.questions, core.settings, core.heartbeats TO dsa_gateway;
GRANT INSERT ON core.commands TO dsa_gateway;
GRANT USAGE ON SEQUENCE core.commands_id_seq TO dsa_gateway;
GRANT ALL ON core.tg_messages TO dsa_gateway;

-- heartbeats every 15 s (TRD Observability): an upsert needs INSERT and UPDATE
GRANT INSERT, UPDATE ON core.heartbeats TO dsa_api, dsa_gateway;
