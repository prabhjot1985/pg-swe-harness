-- 0006_m3_scale_indexes.sql: Composite indexes for high-volume portal queries
-- and Postgres NOTIFY trigger for zero-polling SSE fan-out.

CREATE INDEX IF NOT EXISTS pull_requests_install_updated_idx
    ON pull_requests (installation_id, updated_at DESC, id DESC);

CREATE INDEX IF NOT EXISTS reviews_pr_id_idx
    ON reviews (pull_request_id, superseded ASC, id DESC);

CREATE INDEX IF NOT EXISTS reviews_install_created_idx
    ON reviews (installation_id, created_at DESC);

CREATE INDEX IF NOT EXISTS jobs_serial_key_id_idx
    ON jobs (serial_key, id DESC) WHERE serial_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS jobs_install_status_id_idx
    ON jobs (installation_id, status, id DESC);

CREATE INDEX IF NOT EXISTS tasks_install_id_desc_idx
    ON tasks (installation_id, id DESC);

CREATE INDEX IF NOT EXISTS task_runs_install_created_idx
    ON task_runs (installation_id, created_at DESC);

CREATE OR REPLACE FUNCTION notify_task_update() RETURNS trigger AS $$
DECLARE
    tid BIGINT;
BEGIN
    IF TG_TABLE_NAME = 'tasks' THEN
        tid := NEW.id;
    ELSE
        tid := NEW.task_id;
    END IF;
    PERFORM pg_notify('task_updates', tid::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS tasks_notify_update ON tasks;
CREATE TRIGGER tasks_notify_update
    AFTER INSERT OR UPDATE ON tasks
    FOR EACH ROW EXECUTE FUNCTION notify_task_update();

DROP TRIGGER IF EXISTS task_runs_notify_update ON task_runs;
CREATE TRIGGER task_runs_notify_update
    AFTER INSERT OR UPDATE ON task_runs
    FOR EACH ROW EXECUTE FUNCTION notify_task_update();

DROP TRIGGER IF EXISTS task_run_events_notify_update ON task_run_events;
CREATE TRIGGER task_run_events_notify_update
    AFTER INSERT ON task_run_events
    FOR EACH ROW EXECUTE FUNCTION notify_task_update();
