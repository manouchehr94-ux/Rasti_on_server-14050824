-- REVIEW ONLY. For the dedicated RastiSi DB, AFTER root controller holds
-- authenticated maintenance gate, drains all writers and records baseline.
-- Execute only with psql -X -v ON_ERROR_STOP=1 and explicit owner approval.
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'rastisi_rc_20261111'
       OR session_user <> 'postgres'
       OR (SELECT pg_get_userbyid(datdba) FROM pg_database
           WHERE datname=current_database()) <> 'rastisi_rc_20261111' THEN
        RAISE EXCEPTION 'Unexpected database scope or owner';
    END IF;
    IF (SELECT jsonb_agg(jsonb_build_array(
                CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
                pg_get_userbyid(a.grantor),a.is_grantable)
                ORDER BY a.grantee)
        FROM pg_database d, LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
        WHERE d.datname=current_database() AND a.privilege_type='CONNECT')
       IS DISTINCT FROM '[["PUBLIC","rastisi_rc_20261111",false],["rastisi_rc_20261111","rastisi_rc_20261111",false]]'::jsonb
       THEN RAISE EXCEPTION 'CONNECT grants changed from reviewed snapshot';
    END IF;
    IF EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid())
       OR EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database()) THEN
        RAISE EXCEPTION 'Database is not quiescent';
    END IF;
END $$;
SET LOCAL ROLE rastisi_rc_20261111;
REVOKE CONNECT ON DATABASE rastisi_rc_20261111 FROM PUBLIC;
RESET ROLE;
DO $$
BEGIN
    IF (SELECT array_agg(rolname::text ORDER BY rolname)
        FROM pg_roles WHERE rolcanlogin AND has_database_privilege(oid,current_database(),'CONNECT'))
       IS DISTINCT FROM ARRAY['postgres','rastisi_rc_20261111']::text[]
       OR EXISTS (SELECT FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid())
       OR EXISTS (SELECT FROM pg_prepared_xacts WHERE database=current_database()) THEN
        RAISE EXCEPTION 'Unexpected role, session or prepared transaction';
    END IF;
END $$;
COMMIT;
-- The controller MUST independently re-check after commit, and before
-- migration and reopen; transaction-local checks alone do not fence races.
