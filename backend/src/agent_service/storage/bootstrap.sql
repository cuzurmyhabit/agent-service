-- Idempotent bootstrap run by the admin (superuser) connection during `make db-migrate`.
-- Role passwords are set by the caller (agent_service.storage.migrate) with separate statements.
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS ext AUTHORIZATION agent_service_migrator;
CREATE EXTENSION IF NOT EXISTS vector SCHEMA ext;
CREATE SCHEMA IF NOT EXISTS app AUTHORIZATION agent_service_migrator;
CREATE SCHEMA IF NOT EXISTS rag AUTHORIZATION agent_service_migrator;
CREATE SCHEMA IF NOT EXISTS langgraph AUTHORIZATION agent_service_migrator;

GRANT CONNECT ON DATABASE agent_service TO agent_service_app, agent_service_checkpoint, agent_service_migrator;
GRANT USAGE ON SCHEMA ext TO agent_service_app, agent_service_migrator;
GRANT USAGE ON SCHEMA app, rag TO agent_service_app;
GRANT USAGE ON SCHEMA langgraph TO agent_service_checkpoint;

-- Runtime roles get DML only, never DDL. Objects created later by the migrator inherit these.
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA app
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agent_service_app;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA app
    GRANT USAGE, SELECT ON SEQUENCES TO agent_service_app;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA rag
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agent_service_app;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA rag
    GRANT USAGE, SELECT ON SEQUENCES TO agent_service_app;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA langgraph
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO agent_service_checkpoint;
ALTER DEFAULT PRIVILEGES FOR ROLE agent_service_migrator IN SCHEMA langgraph
    GRANT USAGE, SELECT ON SEQUENCES TO agent_service_checkpoint;

ALTER ROLE agent_service_app SET search_path = app, rag, ext;
ALTER ROLE agent_service_checkpoint SET search_path = langgraph;
ALTER ROLE agent_service_migrator SET search_path = app, rag, ext;

CREATE TABLE IF NOT EXISTS app.schema_migrations (
    version     integer PRIMARY KEY,
    name        text NOT NULL,
    sha256      text NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE app.schema_migrations OWNER TO agent_service_migrator;
GRANT SELECT ON app.schema_migrations TO agent_service_app;
