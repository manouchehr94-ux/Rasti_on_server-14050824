"""Refuse historical reassignment, reopening, or generation rollback in the database."""
from django.db import migrations

RULES = {
    "domainregistry": "OLD.hostname <> NEW.hostname OR NEW.generation < OLD.generation OR NEW.edge_floor < OLD.edge_floor",
    "domainownershipperiod": """
        OLD.store_id <> NEW.store_id OR OLD.hostname <> NEW.hostname
        OR OLD.original_domain_id <> NEW.original_domain_id OR OLD.generation <> NEW.generation
        OR OLD.started_at <> NEW.started_at
        OR OLD.ended_at IS NOT NULL OR OLD.state = 'retired'
        OR (OLD.state = 'proved' AND NEW.state NOT IN ('proved', 'retired'))
        OR (OLD.verified_at IS NOT NULL AND NEW.verified_at IS NULL)
    """,
    "domainownershipevent": "TRUE",
}


def guards(apps, editor):
    # Never allow reassignment via queryset.update while a period references the row.
    changed = """(OLD.store_id <> NEW.store_id OR OLD.hostname <> NEW.hostname
        OR OLD.domain_type <> NEW.domain_type) AND EXISTS (
        SELECT 1 FROM stores_domainownershipperiod WHERE current_domain_id = OLD.id)"""
    canonical = "NEW.hostname <> lower(trim(NEW.hostname)) OR NEW.hostname LIKE '%%.'"
    if editor.connection.vendor == "postgresql":
        editor.execute(f"""
            CREATE FUNCTION guard_bound_domain() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                IF {canonical} OR NEW.hostname !~ '^[a-z0-9.-]+$' OR (TG_OP='UPDATE' AND {changed}) THEN
                    RAISE EXCEPTION 'Invalid domain binding' USING ERRCODE = '23514';
                END IF;
                RETURN NEW;
            END $$;
            CREATE TRIGGER protect_bound_domain BEFORE INSERT OR UPDATE ON stores_storedomain
            FOR EACH ROW EXECUTE FUNCTION guard_bound_domain();
        """)
    elif editor.connection.vendor == "sqlite":
        for op, condition in (("INSERT", canonical), ("UPDATE", f"{canonical} OR ({changed})")):
            editor.execute(f"""
                CREATE TRIGGER protect_bound_domain_{op} BEFORE {op} ON stores_storedomain
                WHEN {condition} OR NEW.hostname GLOB '*[^a-z0-9.-]*'
                BEGIN SELECT RAISE(ABORT, 'Invalid domain binding'); END
            """)
    for model, condition in RULES.items():
        table = "stores_" + model
        if editor.connection.vendor == "postgresql":
            editor.execute(f"""
                CREATE FUNCTION guard_{model}() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF TG_OP = 'DELETE' OR ({condition}) THEN
                        RAISE EXCEPTION 'Immutable ownership history' USING ERRCODE = '23514';
                    END IF;
                    RETURN NEW;
                END $$;
                CREATE TRIGGER protect_{model} BEFORE UPDATE OR DELETE ON {table}
                FOR EACH ROW EXECUTE FUNCTION guard_{model}();
            """)
        elif editor.connection.vendor == "sqlite":
            # SQLite flush uses DELETE rather than TRUNCATE. Application deletes
            # are denied by the history manager and FK protection.
            editor.execute(f"""
                CREATE TRIGGER protect_{model} BEFORE UPDATE ON {table}
                WHEN {condition} BEGIN SELECT RAISE(ABORT, 'Immutable ownership history'); END
            """)
        else:
            raise RuntimeError("Unsupported ownership database")


class Migration(migrations.Migration):
    dependencies = [("stores", "0032_global_hostname")]
    operations = [migrations.RunPython(guards)]
