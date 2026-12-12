-- Execute as postgres, connected to the dedicated DB, only after owner approval.
-- Capture the existing datacl and explicit grants privately before running.
-- Execute with psql -X -v ON_ERROR_STOP=1. A failure rolls back the transaction.
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'rastisi_rc_20261111'
       OR session_user <> 'postgres'
       OR pg_get_userbyid((SELECT datdba FROM pg_database WHERE datname=current_database()))
          <> 'rastisi_rc_20261111' THEN
        RAISE EXCEPTION 'Unexpected database, owner, or operator';
    END IF;
END $$;
REVOKE CONNECT ON DATABASE rastisi_rc_20261111 FROM PUBLIC, rasti_user, rastisi_v6_app;
DO $$
BEGIN
    IF (SELECT array_agg(rolname::text ORDER BY rolname)
        FROM pg_roles WHERE rolcanlogin AND has_database_privilege(oid,current_database(),'CONNECT'))
       IS DISTINCT FROM ARRAY['postgres','rastisi_rc_20261111']::text[]
       OR EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid())
       OR EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database()) THEN
        RAISE EXCEPTION 'An unexpected role, session, or prepared transaction remains';
    END IF;
END $$;
COMMIT;
