-- Layer 3 of the safety model: a login that can only read the public schema.
-- Change the password for anything beyond local development.

CREATE ROLE claude_readonly LOGIN PASSWORD 'readonly_dev_only'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;

DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO claude_readonly', current_database());
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO claude_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO claude_readonly;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO claude_readonly;

-- No grant on schema hr: that data stays invisible to Claude.

-- Belt and braces: even a session that skips our transaction setup is read-only
-- and time-boxed.
ALTER ROLE claude_readonly SET default_transaction_read_only = on;
ALTER ROLE claude_readonly SET statement_timeout = '30s';
ALTER ROLE claude_readonly SET idle_in_transaction_session_timeout = '60s';
