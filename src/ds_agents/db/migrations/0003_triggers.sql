-- 0003_triggers.sql (M1): NOTIFY triggers (TRD "Events", NOTIFY channels) and updated_at maintenance.
-- A payload is a hint; listeners always re-read the table, and a 5 s safety poll covers a lost NOTIFY.

CREATE TRIGGER projects_touch BEFORE UPDATE ON core.projects FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();
CREATE TRIGGER runs_touch BEFORE UPDATE ON core.runs FOR EACH ROW EXECUTE FUNCTION core.touch_updated_at();

CREATE FUNCTION core.notify_command() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('commands', NEW.id::text);
    RETURN NULL;
END $$;
CREATE TRIGGER commands_notify AFTER INSERT ON core.commands FOR EACH ROW EXECUTE FUNCTION core.notify_command();

CREATE FUNCTION core.notify_outbox() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('outbox', NEW.consumer || ':' || NEW.id::text);
    RETURN NULL;
END $$;
CREATE TRIGGER outbox_notify AFTER INSERT OR UPDATE OF status, next_attempt_at ON core.outbox
    FOR EACH ROW WHEN (NEW.status IN ('pending', 'failed')) EXECUTE FUNCTION core.notify_outbox();

CREATE FUNCTION core.notify_gate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_notify('gates', NEW.id);
    RETURN NULL;
END $$;
CREATE TRIGGER gates_notify AFTER INSERT OR UPDATE OF status, deadline_at ON core.gates
    FOR EACH ROW EXECUTE FUNCTION core.notify_gate();
