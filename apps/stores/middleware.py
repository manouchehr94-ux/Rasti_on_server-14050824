"""Request-time Store resolution middleware.

Attaches ``request.store`` (a ``Store`` instance or ``None``) to every
request, using ``apps.stores.resolution.resolve_store_for_request`` as the
sole resolution mechanism. See
``docs/architecture/SAAS_ARCHITECTURE.md`` ("Request Store Context") for
the full policy. This middleware deliberately does NOT:

* redirect, render a response, or make any authorization decision;
* raise — resolution failure always means ``request.store = None``;
* touch ``request.user``, sessions, or ``StoreMembership`` — nothing here
  depends on authentication, which is precisely why this middleware runs
  before ``AuthenticationMiddleware`` in ``shop_core.settings.MIDDLEWARE``;
* query ``ShopSettings`` or any commerce model.

Tenant resolution (this middleware), authentication, authorization, and
data filtering are deliberately kept as separate concerns; this middleware
implements only the first, and nothing downstream currently consumes
``request.store`` — it is infrastructure for future PRs.

A retired hostname (e.g. a generated trial hostname superseded by a paid
permanent handle, ADR-101) needs no special middleware of its own: it is
simply not routing-eligible (``domain_is_eligible_for_routing`` excludes
any ``StoreDomain`` with ``retired_at`` set), so it falls through the exact
same fail-closed path as an unverified/unknown host — a clean 404 via
``resolve_store_for_storefront``, never a redirect. An earlier version of
this module had a dedicated ``HostnameRedirectMiddleware`` that redirected
retired hostnames forever; that behavior was a product-decision mistake
(see ADR-96, superseded by ADR-101) and has been removed, not merely
disabled.
"""

import re

from django.core.exceptions import DisallowedHost, ValidationError
from django.http import (
    HttpResponse, HttpResponseBadRequest, HttpResponseNotFound, HttpResponseRedirect, JsonResponse,
)
from django.http.request import split_domain_port

from .hostnames import normalize_hostname
from .models import StoreDomain
from .resolution import exclude_suspended_or_confirmed_down, resolve_store_for_request, strip_port


DOMAIN_CHECK_PATH = "/.well-known/rastisi-domain-check"
_NONCE_RE = re.compile(r"^[A-Za-z0-9]{8,64}$")
_PRE_ACTIVATION_HTML = (
    "<!doctype html><html lang=\"fa\" dir=\"rtl\"><head><meta charset=\"utf-8\">"
    "<meta name=\"robots\" content=\"noindex,nofollow\"><title>در حال اتصال</title></head>"
    "<body><p>این دامنه در حال اتصال به یک فروشگاه است. لطفاً کمی بعد دوباره تلاش کنید.</p></body></html>"
)


def domain_identity_proof(hostname: str, store, nonce: str) -> str:
    """Opaque proof that ``hostname`` is routed to THIS deployment for THIS store.

    Reveals nothing about the store; only a party that can compute it (this
    deployment, via SECRET_KEY) can produce it, and the nonce makes it unreplayable.
    """
    from django.utils.crypto import salted_hmac

    return salted_hmac("rastisi.domain-identity.v1", f"{hostname}|{store.public_id}|{nonce}").hexdigest()


def _harden(response):
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    response["X-Robots-Tag"] = "noindex, nofollow"
    return response


def _identity_response(request, decision):
    nonce = request.GET.get("nonce", "")
    if request.method != "GET" or not _NONCE_RE.match(nonce):
        return _harden(HttpResponseBadRequest("bad request", content_type="text/plain"))
    return _harden(JsonResponse({"v": 1, "hostname": decision.hostname, "proof": domain_identity_proof(decision.hostname, decision.store, nonce)}))


def _is_platform_admin_path(path: str) -> bool:
    trimmed = path.lstrip("/")
    return trimmed == "admin" or trimmed.startswith("admin/")


class DynamicHostAdmissionMiddleware:
    """Establish Host trust for customer custom domains BEFORE anything host-dependent.

    Position: right after ``TrustedProxyHeaderMiddleware`` and before
    ``SecurityMiddleware`` (``SECURE_SSL_REDIRECT`` builds its redirect from the
    host), tenant resolution, sessions, CSRF and URL building.

    Mechanism for a dynamically admitted host: the request instance's
    ``get_host`` is bound to the already-validated raw ``Host`` header value.
    Django, CSRF, ``build_absolute_uri`` and ``SecurityMiddleware`` all call
    ``request.get_host()`` through the instance, and nothing is global or shared
    between requests, so there is no process-wide relaxation of
    ``ALLOWED_HOSTS``. Only the ``Host`` header is used; ``X-Forwarded-Host``
    stays untrusted (``USE_X_FORWARDED_HOST`` is forbidden in production).

    Rejections are explicit: unknown or malformed hosts raise ``DisallowedHost``
    here (HTTP 400 through Django's standard handling); a known-but-ineligible
    customer domain gets a neutral 404; an unactivated one gets a neutral 503
    plus the identity-proof endpoint. With
    ``RASTISI_DYNAMIC_HOST_ADMISSION_ENABLED`` off this middleware does nothing.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        from .services import host_admission

        if not host_admission.is_enabled():
            return self.get_response(request)

        try:
            request.get_host()
            statically_allowed = True
        except DisallowedHost:
            statically_allowed = False

        raw_host = request._get_raw_host()
        domain_part, _port = split_domain_port(raw_host)
        if not domain_part:
            raise DisallowedHost("Invalid HTTP_HOST header.")

        if host_admission.is_trusted_platform_host(domain_part):
            # platform, merchant-admin and development hosts are governed by ALLOWED_HOSTS alone: no customer-domain lookup at all
            if not statically_allowed:
                raise DisallowedHost("Invalid HTTP_HOST header.")
            return self.get_response(request)
        decision = host_admission.evaluate(domain_part, statically_allowed=statically_allowed)
        if decision.outcome == host_admission.REJECT:
            raise DisallowedHost("Invalid HTTP_HOST header.")
        if decision.outcome == host_admission.DENIED:
            return _harden(HttpResponseNotFound("not found", content_type="text/plain"))
        if decision.outcome in (host_admission.PRE_ACTIVATION, host_admission.FULL):
            if request.path_info == DOMAIN_CHECK_PATH:
                if not statically_allowed:
                    request.get_host = lambda: raw_host
                return _identity_response(request, decision)
            if decision.outcome == host_admission.PRE_ACTIVATION:
                response = HttpResponse(_PRE_ACTIVATION_HTML, status=503, content_type="text/html; charset=utf-8")
                response["Retry-After"] = "300"
                return _harden(response)
            if not statically_allowed:
                request.get_host = lambda: raw_host
                if _is_platform_admin_path(request.path_info):
                    # Django's own /admin/ belongs to the platform. A tenant's storefront domain never serves it (not even the login page).
                    return _harden(HttpResponseNotFound("not found", content_type="text/plain"))
            request.host_admission = decision
        return self.get_response(request)



class StoreResolutionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.store = resolve_store_for_request(request)
        return self.get_response(request)


_ADMIN_PORTAL_PREFIX = "/admin-portal"
_LOCAL_ASSET_PREFIXES = ("/static/", "/media/")


def _is_merchant_admin_or_local_asset_path(path: str) -> bool:
    if path == _ADMIN_PORTAL_PREFIX or path.startswith(f"{_ADMIN_PORTAL_PREFIX}/"):
        return True
    return path.startswith(_LOCAL_ASSET_PREFIXES)


class StorefrontCanonicalRedirectMiddleware:
    """Redirect permanent Rastisi public handle to the active custom domain.

    Tenant resolution remains separate. This middleware only canonicalizes
    public requests from a live PLATFORM_SUBDOMAIN when the same Store has a
    VERIFIED PRIMARY CUSTOM_DOMAIN. Merchant admin and local asset paths stay
    on the Rastisi host.
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        store = getattr(request, "store", None)
        if store is None or _is_merchant_admin_or_local_asset_path(request.path_info):
            return self.get_response(request)

        # Never issue redirects for non-safe methods (e.g. commercial POST checkout/cart operations).
        if request.method not in ("GET", "HEAD"):
            return self.get_response(request)

        try:
            hostname = normalize_hostname(strip_port(request.get_host()))
        except (DisallowedHost, ValidationError):
            return self.get_response(request)

        incoming_platform_domain = StoreDomain.objects.filter(
            store=store,
            hostname=hostname,
            domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            retired_at__isnull=True,
        ).only("id").first()
        if incoming_platform_domain is None:
            return self.get_response(request)

        # the same eligibility contract as routing, plus confirmed-DOWN continuity:
        # never redirect visitors away from a healthy platform fallback to a confirmed DOWN custom domain
        canonical_custom_domain = exclude_suspended_or_confirmed_down(StoreDomain.objects.filter(
            store=store,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            retired_at__isnull=True,
        )).only("hostname").first()
        if canonical_custom_domain is None:
            return self.get_response(request)

        target = f"https://{canonical_custom_domain.hostname}{request.get_full_path()}"
        # Reversible, non-persistent 302 redirect with no-store so browsers never pin a stale
        # redirect destination if the custom domain later goes DOWN, is suspended, or disconnects.
        # RFC 6596 HTTP Link canonical header preserves SEO canonicalization without a persistent 301.
        response = HttpResponseRedirect(target)
        response["Cache-Control"] = "no-store"
        response["Pragma"] = "no-cache"
        response["Vary"] = "Host"
        response["Link"] = f'<{target}>; rel="canonical"'
        return response
