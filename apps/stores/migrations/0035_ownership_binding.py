"""Close raw PostgreSQL insert gaps without rewriting imported evidence."""
from django.db import migrations


def install(apps, editor):
    if editor.connection.vendor != "postgresql":
        return
    editor.execute(r"""
        ALTER TABLE stores_domainregistry ADD CONSTRAINT registry_canonical_host CHECK (
            length(hostname) BETWEEN 1 AND 253 AND
            hostname COLLATE "C" ~ '^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?([.][a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$'
        );
        ALTER TABLE stores_domainownershipperiod ADD CONSTRAINT period_registry_host
            FOREIGN KEY (hostname) REFERENCES stores_domainregistry(hostname);
        DO $$ BEGIN
            IF EXISTS (
                SELECT 1 FROM stores_domainownershipperiod p
                JOIN stores_domainregistry r USING (hostname)
                LEFT JOIN stores_storedomain d ON d.id=p.current_domain_id
                WHERE p.generation > r.generation OR (p.ended_at IS NULL AND
                    (p.generation <> r.generation OR d.hostname IS DISTINCT FROM p.hostname
                     OR d.store_id IS DISTINCT FROM p.store_id))
            ) THEN RAISE EXCEPTION 'Ownership binding mismatch'; END IF;
        END $$;

        CREATE FUNCTION check_open_generation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.generation <> NEW.generation AND EXISTS (
                SELECT 1 FROM stores_domainownershipperiod
                WHERE hostname=OLD.hostname AND ended_at IS NULL
            ) THEN RAISE EXCEPTION 'Close current ownership first' USING ERRCODE='23514'; END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER check_open_generation BEFORE UPDATE OF generation ON stores_domainregistry
            FOR EACH ROW EXECUTE FUNCTION check_open_generation();

        CREATE FUNCTION check_period_identity() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='INSERT' THEN
                PERFORM 1 FROM stores_domainregistry
                    WHERE hostname=NEW.hostname AND generation=NEW.generation FOR UPDATE;
                IF NOT FOUND OR NEW.current_domain_id IS NULL THEN
                    RAISE EXCEPTION 'Invalid initial generation' USING ERRCODE='23514';
                END IF;
                PERFORM 1 FROM stores_storedomain WHERE id=NEW.current_domain_id
                    AND store_id=NEW.store_id AND hostname=NEW.hostname FOR UPDATE;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'Invalid initial binding' USING ERRCODE='23514';
                END IF;
            ELSIF OLD.verified_at IS NOT NULL AND NEW.verified_at < OLD.verified_at THEN
                RAISE EXCEPTION 'Proof timestamp regression' USING ERRCODE='23514';
            END IF;
            IF NEW.state='reserved' AND NEW.verified_at IS NOT NULL THEN
                RAISE EXCEPTION 'Unexpected reservation proof' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER check_period_identity BEFORE INSERT OR UPDATE ON stores_domainownershipperiod
            FOR EACH ROW EXECUTE FUNCTION check_period_identity();
    """)


class Migration(migrations.Migration):
    dependencies = [("stores", "0034_protect_domain_evidence")]
    operations = [migrations.RunPython(install)]
