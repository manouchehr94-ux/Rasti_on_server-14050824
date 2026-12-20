-- REVIEW ONLY. Run exclusively through a reviewed recovery/reopen controller
-- after successful canonical activation or explicitly verified pre-migration abort.
-- Never use to clear an incident or reopen a partially migrated database.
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
       IS DISTINCT FROM '[["rastisi_rc_20261111","rastisi_rc_20261111",false]]'::jsonb
       THEN RAISE EXCEPTION 'CONNECT grants differ from closed state';
    END IF;
END $$;
SET LOCAL ROLE rastisi_rc_20261111;
GRANT CONNECT ON DATABASE rastisi_rc_20261111 TO PUBLIC;
RESET ROLE;
DO $$
BEGIN
    IF (SELECT jsonb_agg(jsonb_build_array(
                CASE WHEN a.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,
                pg_get_userbyid(a.grantor),a.is_grantable)
                ORDER BY a.grantee)
        FROM pg_database d, LATERAL aclexplode(COALESCE(d.datacl,acldefault('d',d.datdba))) a
        WHERE d.datname=current_database() AND a.privilege_type='CONNECT')
       IS DISTINCT FROM '[["PUBLIC","rastisi_rc_20261111",false],["rastisi_rc_20261111","rastisi_rc_20261111",false]]'::jsonb
       THEN RAISE EXCEPTION 'Baseline CONNECT grants were not restored';
    END IF;
END $$;
COMMIT;
