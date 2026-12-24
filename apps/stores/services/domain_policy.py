"""Explicit separation of what a custom domain is *allowed to do* (Phase 1.3 / 1.5).

Ownership verification, public activation and request routing are different
questions. This module answers the request-routing one in a single place:

``DENIED``
    The hostname must not be served at all: store not ACTIVE (suspended,
    closed, provisioning), domain retired, or ownership not verified.
``PRE_ACTIVATION``
    Ownership is verified and the store is active, but the owner has not
    activated the domain (``is_primary`` is only ever set by
    ``activate_custom_domain``). Only a neutral "being connected" response and
    the store-identity proof endpoint are served; no tenant data, no sessions,
    no storefront, no checkout.
``FULL``
    Normal storefront behaviour.

Vocabulary used elsewhere (``domain_lifecycle``): *provisioning eligibility*
(verified + active store), *infrastructure/TLS readiness* (DomainInfrastructure
and the routing/TLS fields), *final owner authorization* (the step-up in the
view layer, enforced in the service by an explicit activation authorization),
*canonical selection* (``resolve_storefront_url_for_store``: primary only), and
*health degradation* (monitoring, never destructive by itself).
"""

from enum import Enum

from django.core.exceptions import ObjectDoesNotExist

from apps.stores.models import StoreDomain
from apps.stores.resolution import domain_is_eligible_for_routing


class ServingMode(str, Enum):
    DENIED = "denied"
    PRE_ACTIVATION = "pre_activation"
    FULL = "full"


def serving_mode(domain: StoreDomain, *, enforce_activation: bool) -> ServingMode:
    """Routing authorization for one ``StoreDomain`` row.

    ``enforce_activation`` is always True for dynamically admitted hosts. For
    hosts that are statically allowed (the legacy manual pattern) it is only
    True when ``RASTISI_ENFORCE_ACTIVATION_FOR_STATIC_CUSTOM_HOSTS`` is set,
    so existing production behaviour is unchanged until the operator has
    reviewed ``reconcile_custom_domains`` output. An operator suspension
    (``DomainInfrastructure.suspended_at``) always wins.
    """
    if domain.verification_status == StoreDomain.VerificationStatus.PROVED:
        infra = _infrastructure(domain)
        if (domain.domain_type == StoreDomain.DomainType.CUSTOM_DOMAIN and domain.store.status == "active"
                and not domain.retired_at and not domain.released_at and not (infra and infra.suspended_at)):
            return ServingMode.PRE_ACTIVATION
        return ServingMode.DENIED
    if not domain_is_eligible_for_routing(domain):
        return ServingMode.DENIED
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        return ServingMode.FULL
    infra = _infrastructure(domain)
    if infra is not None and infra.suspended_at is not None:
        return ServingMode.DENIED
    if not enforce_activation or domain.is_primary or (infra is not None and infra.adopted_at is not None):
        return ServingMode.FULL
    return ServingMode.PRE_ACTIVATION


def _infrastructure(domain: StoreDomain):
    """The domain's infrastructure row or None (one query unless the caller used ``select_related("infrastructure")``)."""
    try:
        return domain.infrastructure
    except ObjectDoesNotExist:
        return None
