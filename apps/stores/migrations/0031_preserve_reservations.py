"""Offline, atomic, deliberately irreversible. Never run old writers during this transition."""
from datetime import timedelta

from django.conf import settings
from django.db import migrations
from django.utils import timezone


def preserve(apps, schema_editor):
    alias = schema_editor.connection.alias

    def rows(model, app="stores"):
        return apps.get_model(app, model).objects.using(alias)

    domains = rows("StoreDomain")
    periods = rows("DomainOwnershipPeriod")
    challenges = rows("DomainOwnershipChallenge")
    senders = rows("EmailSenderIdentity", "notifications")
    ttl = getattr(settings, "RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS", 72)
    # A legacy pending proof was not bound to a source generation. Retain the
    # challenge and require a fresh one. Do not change consumed evidence.
    challenges.filter(consumed_at=None, invalidated_at=None).update(invalidated_at=timezone.now())
    for host in domains.order_by("hostname").values_list("hostname", flat=True).distinct().iterator():
        group = list(domains.filter(hostname=host).order_by("created_at", "pk"))
        registry = rows("DomainRegistry").create(hostname=host)
        for index, d in enumerate(group, 1):
            def refuse(reason):
                raise RuntimeError(f"Ownership backfill refused: domain={d.pk} store={d.store_id} "
                                   f"group={[r.pk for r in group]} reason={reason}")

            if not host or host != host.lower().strip().rstrip(".") or not host.isascii():
                refuse("noncanonical hostname")
            closed = d.released_at is not None
            if closed and (d.is_primary or d.verified_at or d.retired_at or d.domain_type != "custom_domain"
                           or d.verification_status != "unverified" or d.released_at < d.created_at):
                refuse("invalid historical state")
            if index < len(group) and (not closed or d.released_at > group[index].created_at):
                refuse("overlapping or ambiguous chronology")
            infra = rows("DomainInfrastructure").filter(domain=d).first()
            ops = rows("DomainOperation").filter(domain=d)
            assists = rows("DomainAssistRequest").filter(domain=d)
            grants = rows("DomainActivationGrant").filter(domain=d)
            proofs = challenges.filter(consumed_domain=d)
            mail = senders.filter(domain=d)
            for qs in (assists, grants, proofs):
                if qs.exclude(store_id=d.store_id, hostname=host).exists():
                    refuse("tenant or host mismatch")
            if mail.exclude(store_id=d.store_id).exists() or ops.exclude(hostname=host).exists():
                refuse("invalid sender or operation")
            if closed:
                if proofs.exists() or grants.filter(consumed_at__isnull=False).exists():
                    refuse("prior proof or activation")
                if infra and (infra.state != "not_provisioned" or infra.suspended_at or infra.dns_last_summary.get("pending_edge_cleanup")):
                    refuse("unconfirmed edge cleanup")
                if ops.exclude(status__in=["failed", "cancelled"], submitted_at=None, attempt=0).exists():
                    refuse("external dispatch cannot be excluded")
                for req in assists:
                    if req.status in ("requested", "assigned", "in_progress", "awaiting_customer") or (
                        req.external_access not in ("not_used", "revoked_confirmed")
                        or any(e.get("status") not in ("failed", "committed")
                               for e in req.completion_evidence.get("journal", []))
                    ):
                        refuse("unresolved assistance")
            state = ("released" if closed else "retired" if d.retired_at else
                     "proved" if d.verified_at else "reserved")
            period = periods.create(
                store_id=d.store_id, hostname=host, generation=index, original_domain_id=d.pk,
                current_domain_id=None if closed else d.pk, state=state, started_at=d.created_at,
                ended_at=d.released_at, verified_at=d.verified_at, release_reason="legacy_release" if closed else "",
                reservation_expires_at=d.created_at + timedelta(hours=ttl) if ttl > 0 else None,
                verification_method="legacy" if d.verified_at else "",
                sender_identity_id=mail.values_list("pk", flat=True).first(),
            )
            rows("DomainOwnershipEvent").create(
                period=period, hostname=host, store_id=d.store_id, source="stores.0031",
                event_type="imported", new_state=state, occurred_at=d.released_at or d.created_at,
            )
            registry.generation = index
            registry.edge_floor = max(registry.edge_floor, infra.edge_generation if infra else 0,
                                      ops.order_by("-generation").values_list("generation", flat=True).first() or 0)
            proofs.update(consumed_period=period)
            for qs in (assists, grants, ops, rows("DomainInfrastructure").filter(domain=d)):
                expected = qs.count()
                if qs.update(period=period, **({"domain": None} if closed else {})) != expected:
                    refuse("relationship count changed")
            if closed:
                mail.update(domain=None, status="inactive", next_check_at=None)
                # All concrete FKs have been accounted for. A new dependency
                # must abort instead of letting the ORM cascade into history.
                for rel in d._meta.related_objects:
                    if rel.related_model.objects.using(alias).filter(**{rel.field.attname: d.pk}).exists():
                        refuse(f"unmigrated {rel.related_model._meta.label}")
                count, _ = domains.filter(pk=d.pk, released_at__isnull=False).delete()
                if count != 1:
                    refuse("unexpected cascade")
        registry.save(using=alias)


class Migration(migrations.Migration):
    dependencies = [
        ("stores", "0030_ownership_history"),
        ("notifications", "0009_webpushpolicy"),
    ]
    operations = [migrations.RunPython(preserve)]
