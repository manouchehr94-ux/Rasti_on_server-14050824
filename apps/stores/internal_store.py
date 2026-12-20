"""Sealed identity and invariants for the internal Platform Master workspace store.

Platform Master Studio requires a non-merchant ``Store`` container for
platform-owned drafts and ``MediaAsset`` records without depending on any
customer store. This module is the single source of truth for:

* Reserved slug and subdomain identifiers (blocked at merchant provisioning and
  subdomain normalization).
* Strict fail-closed validation on ``get_or_create_platform_master_store`` so an
  existing tenant colliding on the reserved slug/subdomain is never hijacked,
  mutated, or silently hidden.
* ``merchant_stores_queryset`` so Platform Admin lists, counts, detail/lifecycle
  endpoints, and tenant host resolution never treat the sealed internal record
  as a merchant store or make it routable.
"""

from django.db import IntegrityError, transaction
from django.db.models import Q

PLATFORM_MASTER_STORE_SLUG = "rastisi-platform-master"
PLATFORM_MASTER_STORE_SUBDOMAIN = "platform-master-internal"
PLATFORM_MASTER_STORE_NAME = "استودیو مستر پلتفرم راستی‌سی"

RESERVED_INTERNAL_STORE_SLUGS = frozenset({
    PLATFORM_MASTER_STORE_SLUG,
    PLATFORM_MASTER_STORE_SUBDOMAIN,
})


class PlatformMasterStoreCollisionError(RuntimeError):
    """Raised when an existing Store violates the sealed internal platform store invariants."""


def _internal_store_q():
    """QuerySet filter matching ONLY a sealed internal platform master store."""
    from apps.stores.models import Store

    return Q(
        slug=PLATFORM_MASTER_STORE_SLUG,
        admin_subdomain=PLATFORM_MASTER_STORE_SUBDOMAIN,
        status=Store.Status.CLOSED,
    )


def is_internal_platform_store(store) -> bool:
    """Return True iff ``store`` satisfies the sealed internal platform store identity."""
    if store is None:
        return False
    from apps.stores.models import Store

    return bool(
        store.slug == PLATFORM_MASTER_STORE_SLUG
        and store.admin_subdomain == PLATFORM_MASTER_STORE_SUBDOMAIN
        and store.status == Store.Status.CLOSED
        and not store.domains.exists()
        and not store.memberships.exists()
        and not store.subscriptions.exists()
    )


def merchant_stores_queryset(queryset=None):
    """Return a Store QuerySet excluding ONLY the sealed internal platform store.

    Any genuine merchant store—even an unexpected pre-existing record with a
    colliding slug that is ACTIVE or has domains/memberships—is NOT silently
    hidden by this filter.
    """
    from apps.stores.models import Store

    qs = Store.objects.all() if queryset is None else queryset
    return qs.exclude(
        _internal_store_q()
        & Q(domains__isnull=True)
        & Q(memberships__isnull=True)
        & Q(subscriptions__isnull=True)
    )


def _validate_sealed_internal_store(store) -> None:
    from apps.stores.models import Store

    reasons = []
    if store.slug != PLATFORM_MASTER_STORE_SLUG:
        reasons.append(f"unexpected slug={store.slug!r}")
    if store.admin_subdomain != PLATFORM_MASTER_STORE_SUBDOMAIN:
        reasons.append(f"unexpected admin_subdomain={store.admin_subdomain!r}")
    if store.status != Store.Status.CLOSED:
        reasons.append(f"unexpected status={store.status!r}")
    if store.domains.exists():
        reasons.append("has StoreDomain records")
    if store.memberships.exists():
        reasons.append("has StoreMembership records")
    if store.subscriptions.exists():
        reasons.append("has StoreSubscription records")
    if reasons:
        raise PlatformMasterStoreCollisionError(
            "Reserved platform master store identifier collision: " + "; ".join(reasons)
        )


def get_or_create_platform_master_store():
    """Return the sealed internal platform workspace Store, failing closed on collision."""
    from apps.stores.models import Store

    collision_q = Q(slug__iexact=PLATFORM_MASTER_STORE_SLUG) | Q(
        admin_subdomain__iexact=PLATFORM_MASTER_STORE_SUBDOMAIN
    )
    existing = list(Store.objects.filter(collision_q).order_by("pk"))
    if existing:
        if len(existing) > 1:
            raise PlatformMasterStoreCollisionError(
                "Multiple Store records collide with reserved platform master identifiers."
            )
        _validate_sealed_internal_store(existing[0])
        return existing[0]

    try:
        with transaction.atomic():
            store = Store.objects.create(
                slug=PLATFORM_MASTER_STORE_SLUG,
                name=PLATFORM_MASTER_STORE_NAME,
                admin_subdomain=PLATFORM_MASTER_STORE_SUBDOMAIN,
                status=Store.Status.CLOSED,
            )
            return store
    except IntegrityError:
        existing = list(Store.objects.filter(collision_q).order_by("pk"))
        if len(existing) == 1:
            _validate_sealed_internal_store(existing[0])
            return existing[0]
        raise PlatformMasterStoreCollisionError(
            "Concurrent collision while initializing internal platform master store."
        )
