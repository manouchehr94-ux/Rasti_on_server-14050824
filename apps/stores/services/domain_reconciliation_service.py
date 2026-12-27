"""Read-only classification and explicit adoption of existing (manually provisioned) custom domains (P1-R05).

``reconcile`` never changes anything. ``adopt`` only records that an operator reviewed a domain
(``DomainInfrastructure.adopted_at``); it never promotes a domain to primary, never retires one, never queues an edge
operation and never touches a certificate. ``unadopt`` reverses it.
"""

from dataclasses import asdict, dataclass, field

from django.conf import settings
from django.http.request import validate_host
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.stores.hostnames import is_rastisi_owned_hostname
from apps.stores.models import DomainInfrastructure, Store, StoreDomain

V = StoreDomain.VerificationStatus

ACTIVE_PRIMARY = "active_primary"
LEGACY_OPERATIONAL = "legacy_operational"
VERIFIED_NEVER_ACTIVATED = "verified_never_activated"
AWAITING_OWNERSHIP = "awaiting_ownership"
RETIRED = "retired"
INVALID = "invalid"
REVIEW = "operator_review"

RECOMMENDATION = {
    ACTIVE_PRIMARY: "none: serving. Optional: record it with --adopt so strict mode keeps it explicitly.",
    LEGACY_OPERATIONAL: "review: DNS and TLS were seen working but the domain was never activated. Either --adopt (keep serving, no promotion) or let the owner activate it.",
    VERIFIED_NEVER_ACTIVATED: "none: ownership verified, owner has not activated. Dynamic admission shows the neutral page until activation.",
    AWAITING_OWNERSHIP: "none: waiting for the owner to publish the TXT record.",
    RETIRED: "none: retired hostnames never route and are never reassigned.",
    INVALID: "fix the data inconsistency listed in reasons before any further change.",
    REVIEW: "inspect manually.",
}


@dataclass
class Finding:
    domain_id: int
    hostname: str
    store_slug: str
    classification: str
    statically_allowed: bool
    adopted: bool
    tls_expires_at: str
    reasons: list = field(default_factory=list)
    recommendation: str = ""

    def as_dict(self):
        return asdict(self)


def _statically_allowed(hostname: str) -> bool:
    allowed = list(getattr(settings, "ALLOWED_HOSTS", ()))
    return bool(allowed) and validate_host(hostname, allowed)


def classify(domain: StoreDomain) -> Finding:
    infra = DomainInfrastructure.objects.filter(domain_id=domain.pk).first()
    reasons: list[str] = []
    store = domain.store
    if domain.retired_at is not None:
        kind = RETIRED
        reasons.append("retired_at is set")
    elif is_rastisi_owned_hostname(domain.hostname):
        kind = INVALID
        reasons.append("custom domain inside the platform namespace")
    elif domain.is_primary and domain.verification_status != V.VERIFIED:
        kind = INVALID
        reasons.append("primary domain that is not verified")
    elif domain.verification_status == V.VERIFIED and domain.verified_at is None:
        kind = INVALID
        reasons.append("verified without verified_at")
    elif domain.verification_status != V.VERIFIED:
        kind = AWAITING_OWNERSHIP
        reasons.append(f"verification_status={domain.verification_status}")
    elif domain.is_primary:
        kind = ACTIVE_PRIMARY
        if store.status != Store.Status.ACTIVE:
            kind = REVIEW
            reasons.append(f"primary domain of a {store.status} store")
    elif domain.routing_status == StoreDomain.RoutingStatus.CONNECTED and domain.tls_status == StoreDomain.TlsStatus.READY:
        kind = LEGACY_OPERATIONAL
        reasons.append("verified and previously seen routing+TLS ready, never activated")
    else:
        kind = VERIFIED_NEVER_ACTIVATED
        reasons.append("verified, not activated, routing/TLS not proven")
    return Finding(
        domain_id=domain.pk, hostname=domain.hostname, store_slug=store.slug, classification=kind,
        statically_allowed=_statically_allowed(domain.hostname), adopted=bool(infra and infra.adopted_at),
        tls_expires_at=domain.tls_certificate_expires_at.isoformat() if domain.tls_certificate_expires_at else "",
        reasons=reasons, recommendation=RECOMMENDATION[kind],
    )


def reconcile() -> list[Finding]:
    """Classify every custom domain. Pure read; deterministic order."""
    domains = StoreDomain.objects.filter(domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, released_at__isnull=True).select_related("store").order_by("hostname")
    return [classify(domain) for domain in domains]


def summarize(findings) -> dict:
    out: dict = {}
    for finding in findings:
        out[finding.classification] = out.get(finding.classification, 0) + 1
    return out


class AdoptionError(Exception):
    pass


def adopt(*, domain: StoreDomain, note: str, actor=None) -> DomainInfrastructure:
    finding = classify(domain)
    if finding.classification not in (ACTIVE_PRIMARY, LEGACY_OPERATIONAL):
        raise AdoptionError(f"{domain.hostname} is {finding.classification}; only active or legacy-operational domains can be adopted")
    infra, _ = DomainInfrastructure.objects.get_or_create(domain=domain)
    if infra.adopted_at is None:
        infra.adopted_at = timezone.now()
        infra.adoption_note = (note or "")[:255]
        infra.manual_config_detected = True
        if domain.tls_certificate_expires_at and infra.certificate_not_after is None:
            infra.certificate_not_after = domain.tls_certificate_expires_at
        infra.save()
        record_audit_event(
            store=domain.store, actor=actor if getattr(actor, "pk", None) else None, action_code="store.custom_domain_adopted",
            object_type="StoreDomain", object_id=domain.pk, object_label=domain.hostname, after={"classification": finding.classification},
        )
    return infra


def unadopt(*, domain: StoreDomain, actor=None) -> bool:
    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    if infra is None or infra.adopted_at is None:
        return False
    infra.adopted_at = None
    infra.adoption_note = ""
    infra.save(update_fields=["adopted_at", "adoption_note", "updated_at"])
    record_audit_event(
        store=domain.store, actor=actor if getattr(actor, "pk", None) else None, action_code="store.custom_domain_unadopted",
        object_type="StoreDomain", object_id=domain.pk, object_label=domain.hostname,
    )
    return True
