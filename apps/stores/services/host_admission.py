"""Dynamic, fail-closed Host admission for verified custom domains (D-01).

Django validates ``Host`` against the static ``ALLOWED_HOSTS`` list, so before
this module every new custom domain needed an environment change plus a
restart. ``DynamicHostAdmissionMiddleware`` (``apps.stores.middleware``) asks
this module only when Django has *already* rejected a host. A host is admitted
only if the database holds a ``StoreDomain`` that is

* a ``CUSTOM_DOMAIN`` with the exact normalized hostname,
* ownership-``VERIFIED`` and not retired,
* attached to an ``ACTIVE`` store (``domain_is_eligible_for_routing``),
* not inside a Rastisi-owned namespace and not an IP literal.

This is the same eligibility rule tenant resolution applies, so admission can
never accept a host that resolution would then refuse, and never a wildcard.

Invalidation contract: admissions are cached per process for
``RASTISI_DYNAMIC_HOST_ADMISSION_TTL_SECONDS`` (default 10 s, positives only).
``StoreDomain``/``Store`` saves and deletes clear the cache of the saving
process immediately; other workers, and writes that bypass signals
(``QuerySet.update``), converge within the TTL. Suspension, removal and
reassignment therefore take effect within that bound.
"""

import ipaddress
import threading
import time

from django.conf import settings
from django.core.exceptions import ValidationError

from apps.stores.hostnames import is_rastisi_owned_hostname, normalize_hostname

DEFAULT_TTL_SECONDS = 10
_MAX_CACHE_ENTRIES = 50_000

_lock = threading.Lock()
_admitted: dict[str, tuple[int, float]] = {}


def _ttl_seconds() -> float:
    try:
        return max(0.0, float(getattr(settings, "RASTISI_DYNAMIC_HOST_ADMISSION_TTL_SECONDS", DEFAULT_TTL_SECONDS)))
    except (TypeError, ValueError):
        return float(DEFAULT_TTL_SECONDS)


def is_enabled() -> bool:
    return bool(getattr(settings, "RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED", True))


def clear_cache() -> None:
    with _lock:
        _admitted.clear()


def canonical_candidate(domain_part: str) -> str | None:
    """Return the canonical hostname for an already port-stripped Host, or ``None``.

    Rejects anything ``normalize_hostname`` rejects, IP literals, and Rastisi's
    own namespace (those hosts are governed by ``ALLOWED_HOSTS`` only).
    """
    if not domain_part:
        return None
    try:
        hostname = normalize_hostname(domain_part)
    except ValidationError:
        return None
    try:
        ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        pass
    else:
        return None
    if is_rastisi_owned_hostname(hostname):
        return None
    return hostname


def _lookup_eligible(hostname: str) -> int | None:
    from apps.stores.models import StoreDomain
    from apps.stores.resolution import domain_is_eligible_for_routing

    domain = (
        StoreDomain.objects.select_related("store")
        .filter(hostname=hostname, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN)
        .first()
    )
    if domain is None or not domain_is_eligible_for_routing(domain):
        return None
    return domain.store_id


def admitted_store_id_for_host(domain_part: str) -> int | None:
    """Store id the host is admitted for, or ``None`` (fail closed)."""
    if not is_enabled():
        return None
    hostname = canonical_candidate(domain_part)
    if hostname is None:
        return None

    now = time.monotonic()
    with _lock:
        cached = _admitted.get(hostname)
        if cached is not None and cached[1] > now:
            return cached[0]

    store_id = _lookup_eligible(hostname)
    if store_id is None:
        with _lock:
            _admitted.pop(hostname, None)
        return None

    ttl = _ttl_seconds()
    if ttl > 0:
        with _lock:
            if len(_admitted) >= _MAX_CACHE_ENTRIES:
                _admitted.clear()
            _admitted[hostname] = (store_id, now + ttl)
    return store_id
