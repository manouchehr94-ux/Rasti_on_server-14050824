"""Fail-closed Host admission for customer custom domains (D-01, P1-R01..R04).

Contract
--------
* **No cache.** Every request to a non-platform host does one indexed lookup of
  ``StoreDomain.hostname`` (the same single query tenant resolution used to do;
  the result is handed to ``resolve_store_for_request`` so the request pays
  once). Suspension, retirement, reassignment and deletion therefore take
  effect on the next request in *every* worker, with nothing to invalidate.
* **Platform hosts are never looked up**: ``*.rastisi.ir`` (owned suffixes),
  ``RASTISI_PLATFORM_HOSTS``, ``RASTISI_PLATFORM_ADMIN_HOSTS``, development
  hosts and IP literals are governed by the static ``ALLOWED_HOSTS`` only.
* **Customer hosts**: a ``StoreDomain`` row of type CUSTOM_DOMAIN decides, even
  when the name also appears in ``DJANGO_ALLOWED_HOSTS`` (legacy pattern).
  The static list can no longer keep an ineligible customer domain alive.
* Hosts that are not statically allowed are admitted only for a CUSTOM_DOMAIN
  row whose ``serving_mode`` is not DENIED. No wildcard, no ``*``. A host that
  lost eligibility is rejected exactly like an unknown host (400).
"""

from dataclasses import dataclass

from django.conf import settings

from apps.stores.hostnames import is_rastisi_owned_hostname, normalize_hostname
from apps.stores.services.domain_policy import ServingMode, serving_mode

PASS_THROUGH = "pass_through"
REJECT = "reject"
DENIED = "denied"
PRE_ACTIVATION = "pre_activation"
FULL = "full"


@dataclass(frozen=True)
class HostDecision:
    outcome: str
    hostname: str = ""
    store: object = None
    domain: object = None
    statically_allowed: bool = False


def is_enabled() -> bool:
    return bool(getattr(settings, "RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED", False))


def strict_for_static_hosts() -> bool:
    return bool(getattr(settings, "RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS", False))


def _is_ip_literal(host: str) -> bool:
    import ipaddress

    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def is_trusted_platform_host(host: str) -> bool:
    """Hosts the platform itself owns; never subject to customer-domain rules."""
    from apps.stores.resolution import _is_development_host

    host = host.lower().rstrip(".")
    if _is_ip_literal(host) or _is_development_host(host):
        return True
    platform_hosts = set(getattr(settings, "RASTISI_PLATFORM_HOSTS", ())) | set(
        getattr(settings, "RASTISI_PLATFORM_ADMIN_HOSTS", ())
    )
    if host in platform_hosts:
        return True
    return is_rastisi_owned_hostname(host)


def evaluate(domain_part: str, *, statically_allowed: bool) -> HostDecision:
    """Decide what to do with a port-stripped Host value."""
    from django.core.exceptions import ValidationError

    from apps.stores.models import StoreDomain

    if domain_part and is_trusted_platform_host(domain_part):
        return HostDecision(PASS_THROUGH if statically_allowed else REJECT, domain_part.lower(), statically_allowed=statically_allowed)
    try:
        hostname = normalize_hostname(domain_part)
    except ValidationError:
        return HostDecision(PASS_THROUGH if statically_allowed else REJECT, statically_allowed=statically_allowed)

    row = StoreDomain.objects.select_related("store", "infrastructure").filter(hostname=hostname, released_at__isnull=True).first()
    if row is None or row.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        return HostDecision(PASS_THROUGH if statically_allowed else REJECT, hostname, statically_allowed=statically_allowed)

    enforce = (not statically_allowed) or strict_for_static_hosts()
    mode = serving_mode(row, enforce_activation=enforce)
    outcome = {ServingMode.DENIED: DENIED, ServingMode.PRE_ACTIVATION: PRE_ACTIVATION, ServingMode.FULL: FULL}[mode]
    if outcome == DENIED and not statically_allowed:
        # A dynamically admitted host that lost eligibility must look exactly like an unknown host (400), so the response
        # does not reveal that the name is a registered customer domain. Statically allowed hosts keep the legacy 404.
        outcome = REJECT
    return HostDecision(outcome, hostname, store=row.store, domain=row, statically_allowed=statically_allowed)
