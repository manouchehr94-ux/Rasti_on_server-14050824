"""Run via manage.py shell on a disposable, fully migrated 0029 test clone.
See docs/domains/OWNERSHIP_HISTORY.md. Never use on a persistent database.
"""
import os
import subprocess
import sys
from datetime import timedelta

from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.utils.timezone import now

N1 = "c4073b7319507833c7a6c32f46ffce2d13d6f235"
OLD = os.environ["RASTISI_N1_CHECKOUT"]
db = connection.settings_dict
if (not __debug__ or connection.vendor != "postgresql" or db["HOST"] != "127.0.0.1"
        or not db["NAME"].startswith("test_history_") or not os.environ.get("DATABASE_URL")):
    raise RuntimeError("Requires a disposable loopback test_history_* PostgreSQL database")
if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=OLD, text=True).strip() != N1:
    raise RuntimeError("Wrong N-1 checkout")
subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=OLD, check=True)
executor = MigrationExecutor(connection)
base = ("stores", "0029_domain_reservation_release_and_challenges")
assert base in executor.loader.applied_migrations
assert not any(a == "stores" and m > base[1] for a, m in executor.loader.applied_migrations)
legacy = executor.loader.project_state([base]).apps


def table(name):
    return legacy.get_model("stores", name).objects


def old_app(before):
    code = """
from apps.stores.resolution import resolve_store_for_hostname_or_none as resolve
from apps.stores.models import StoreDomain as D, Store
from django.db import IntegrityError, transaction, connection
assert connection.settings_dict['NAME'] == expected
assert connection.settings_dict['HOST'] == '127.0.0.1'
assert str(connection.settings_dict['PORT']) == port
for name in ['brand','proof','paused','failed','removed','disconnected','cleanup']:
    host = name + '.example.com'
    store = resolve(host)
    print('N-1', name, store and store.slug)
    if before and name == 'brand':
        assert D.objects.filter(hostname=host).first().store.slug == 'alpha'
        assert store is None
    elif before:
        assert store.slug == name
    else:
        assert (store.slug if store else None) == ('beta' if name == 'brand' else None)
if not before:
    from apps.stores.services import domain_verification_service as service
    from django.utils.timezone import now
    alpha = Store.objects.get(slug='alpha')
    proof = D.objects.get(hostname='proof.example.com')
    assert proof.verification_status == 'proved'
    assert not alpha.domains.filter(hostname='brand.example.com').exists()
    assert not hasattr(D, 'ownership_period')
    try:
        service.activate_custom_domain(store=proof.store, domain=proof, actor=None)
    except service.DomainVerificationError:
        print('N-1 refused PROVED activation')
    else:
        raise AssertionError('N-1 activated proof')
    for action in [
        lambda: D.objects.create(hostname='unsafe.example.com',store=Store.objects.get(slug='beta')),
        lambda: D.objects.create(hostname='brand.example.com', store=alpha),
        lambda: service.begin_dns_verification(domain=proof, actor=None),
        lambda: D.objects.filter(pk=proof.pk).update(verification_status='verified', verified_at=now()),
        lambda: D.objects.filter(pk=proof.pk).update(store=alpha),
        lambda: D.objects.filter(pk=proof.pk).update(domain_type='platform_subdomain'),
        lambda: D.objects.filter(pk=proof.pk).update(routing_checked_at=now(), tls_checked_at=now()),
        lambda: D.objects.filter(pk=proof.pk).update(is_primary=True),
        lambda: D.objects.filter(hostname='brand.example.com').update(is_primary=False, retired_at=now()),
        lambda: D.objects.filter(hostname='proof.example.com')._raw_delete('default'),
    ]:
        try:
            with transaction.atomic():
                action()
        except IntegrityError as exc:
            assert 'offline' in str(exc) or 'Invalid domain binding' in str(exc)
            print('blocked N-1 mutation')
        else:
            raise AssertionError('unsafe N-1 mutation')
    assert Store.objects.filter(slug='alpha').update(name='Alpha') == 1
    alpha.refresh_from_db()
    assert alpha.name == 'Alpha'
    assert resolve('brand.example.com').slug == 'beta' and resolve(proof.hostname) is None
    print('N-1 Store update and tenant isolation OK')
"""
    prelude = f"before={before!r}; expected={db['NAME']!r}; port={str(db['PORT'])!r}\n"
    subprocess.run([sys.executable, "manage.py", "shell", "-c", prelude + code],
                   cwd=OLD, check=True, env=dict(os.environ, DJANGO_SETTINGS_MODULE="shop_core.settings"))


def tenant(slug):
    return table("Store").create(name=slug, slug=slug, status="active", platform_code=slug[:9], admin_subdomain=slug)


host = "brand.example.com"
domains = table("StoreDomain")
assert not domains.filter(domain_type="custom_domain").exists()
alpha, beta = tenant("alpha"), tenant("beta")
t = now()
first = domains.create(store=alpha, hostname=host, released_at=t-timedelta(days=3))
second = domains.create(store=alpha, hostname=host, released_at=t-timedelta(days=1))
domains.filter(pk=first.pk).update(created_at=t-timedelta(days=5))
domains.filter(pk=second.pk).update(created_at=t-timedelta(days=4))  # deliberately overlapping
current = domains.create(store=beta, hostname=host, is_primary=True, verified_at=t, verification_status="verified")
table("DomainInfrastructure").create(domain=first, edge_generation=9)
table("DomainOperation").create(domain=first, kind="inspect", hostname=host, status="cancelled")
req = table("DomainAssistRequest").create(store=alpha, domain=first, hostname=host, consented_at=t,
    expires_at=t, status="completed", completion_evidence={"journal": [{"status": "committed", "attempt_id": "synthetic"}]})
table("DomainAssistMessage").create(assist=req, body="synthetic message", role="customer")
table("DomainOwnershipChallenge").create(store=beta, hostname=host, token_hash="1"*64, expires_at=t,
                                         consumed_at=t, consumed_domain=current)
for name in ["proof", "paused", "failed", "removed", "disconnected", "cleanup"]:
    d = domains.create(hostname=name+".example.com", store=tenant(name), verification_status="verified",
                       verified_at=t, is_primary=name != "proof")
    table("DomainInfrastructure").create(domain=d, state=name if name in ["failed", "removed"] else "certificate_ready",
        suspended_at=t if name in ["paused", "disconnected"] else None, suspension_reason=name,
        dns_last_summary={"pending_edge_cleanup": {"edge_generation": 10}} if name == "cleanup" else {})
old_app(True)
reverse = [("stores", "0028_domain_operations_visibility")]
try:
    MigrationExecutor(connection).migrate(reverse)
except IntegrityError as exc:
    assert "hostname" in str(exc)
    print("Expected reverse failure", exc)
else:
    raise AssertionError("Expected duplicate key")
from apps.stores.models import (DomainAssistMessage, DomainInfrastructure, DomainOwnershipChallenge,
                                DomainOwnershipPeriod, StoreDomain)

try:
    call_command("migrate", interactive=False, verbosity=0)
except RuntimeError as exc:
    assert "overlapping" in str(exc)
    print(exc)
else:
    raise AssertionError("Ambiguous backfill accepted")
assert not DomainOwnershipPeriod.objects.exists()
assert domains.filter(hostname=host).count() == 3
domains.filter(pk=second.pk).update(created_at=t-timedelta(days=2))
call_command("migrate", interactive=False, verbosity=0)


def verify():
    rows = DomainOwnershipPeriod.objects.filter(hostname=host).order_by("generation")
    assert list(rows.values_list("original_domain_id", "store_id", "generation")) == [
        (first.pk, alpha.pk, 1), (second.pk, alpha.pk, 2), (current.pk, beta.pk, 3)]
    msg = DomainAssistMessage.objects.get(assist_id=req.pk)
    assert msg.body == "synthetic message" and msg.assist.period.original_domain_id == first.pk
    assert msg.assist.domain_id is None and msg.assist.completion_evidence == req.completion_evidence
    assert DomainOwnershipChallenge.objects.get(consumed_domain_id=current.pk).consumed_period.original_domain_id == current.pk
    assert StoreDomain.objects.get(hostname=host).pk == current.pk
    connection.check_constraints()
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='stores_storedomain'::regclass")
        assert ("UNIQUE (hostname)",) in cursor.fetchall()


verify()
t = now()
StoreDomain.objects.filter(pk=current.pk).update(tls_status="ready", routing_status="connected", tls_checked_at=t,
    routing_checked_at=t, tls_certificate_expires_at=t+timedelta(days=10))
DomainInfrastructure.objects.create(domain_id=current.pk, state="certificate_ready", edge_generation=10,
    dns_last_summary={"identity_check": {"ok": True, "store_id": beta.pk, "hostname": host,
                                         "checked_at": t.isoformat(), "edge_generation": 10, "cert_fingerprint": "ab"*32}})
call_command("domain_rollback_gate", "freeze")
old_app(False)
verify()
call_command("domain_rollback_gate", "resume")
try:
    MigrationExecutor(connection).migrate(reverse)
except IrreversibleError as exc:
    print("Expected populated reverse refusal", exc)
else:
    raise AssertionError("History reversal was permitted")
verify()
# Django reverses migrations individually. Reconcile any metadata-only step
# already unwound before the irreversible operation refused to run.
call_command("migrate", interactive=False, verbosity=0)
executor = MigrationExecutor(connection)
assert not executor.migration_plan(executor.loader.graph.leaf_nodes())
verify()
print("PASS: preserved three periods, current identity, consent journal, message, challenge and global UNIQUE")
