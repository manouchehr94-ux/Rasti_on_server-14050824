"""دامنه‌ی اختصاصیِ اختیاری (Section 12) — چهارمین مفهومِ متمایز §3.6-3.7
(جدا از نامِ نمایشی، نامِ دائمی روی rastisi.ir، و میزبانِ راستیسی).

قاعده‌ی مطلق: یک دامنه هرگز توسطِ خودِ تاجر «تأییدشده» علامت زده نمی‌شود —
تنها راهِ رسیدن به ``VERIFIED``، یک جست‌وجویِ واقعیِ رکوردِ DNS TXT است که
این ماژول خودش انجام می‌دهد (``dnspython``)، نه یک چک‌باکس در فرم. شکستِ
جست‌وجو هرگز چیزی را «تأییدشده» نمی‌کند و فاکتور را در همان وضعیتِ
``PENDING`` نگه می‌دارد تا تاجر بتواند دوباره تلاش کند."""

import hashlib
import hmac
import ipaddress
import secrets
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta

import dns.exception
import dns.resolver
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.stores.hostnames import is_rastisi_owned_hostname, normalize_hostname
from apps.stores.models import Store, StoreDomain
from apps.stores.services import dns_simulation, dns_verification_mode, netsafe

VERIFICATION_RECORD_PREFIX = "_rastisi-verify"
VERIFICATION_VALUE_PREFIX = "rastisi-verify="
TAKEOVER_VALUE_PREFIX = "rastisi-verify-takeover="
DEFAULT_UNVERIFIED_CLAIM_TTL_HOURS = 72
DNS_LOOKUP_TIMEOUT_SECONDS = 5.0


class DomainVerificationError(Exception):
    """خطای قابل‌نمایشِ درخواست/تأییدِ دامنه‌ی اختصاصی."""


def verification_record_name(hostname: str) -> str:
    return f"{VERIFICATION_RECORD_PREFIX}.{hostname}"


def _normalize_or_raise(raw_hostname: str) -> str:
    try:
        hostname = normalize_hostname(raw_hostname)
    except ValidationError as exc:
        raise DomainVerificationError("؛ ".join(exc.messages)) from exc

    try:
        ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        pass
    else:
        # An IP literal can never prove ownership with a TXT record, and the later routing/TLS probes must never be pointed at
        # an arbitrary address (SSRF) — only real domain names are accepted.
        raise DomainVerificationError("به‌جای آدرس IP، نامِ دامنه را وارد کنید (مثل shop.example.com).")

    if is_rastisi_owned_hostname(hostname):
        raise DomainVerificationError(
            "دامنه‌ی اختصاصی نمی‌تواند زیردامنه‌ای از خودِ راستیسی باشد؛ برای نامِ دائمی از "
            "بخشِ «نامِ دائمی فروشگاه» استفاده کنید."
        )
    from apps.core import seo_policy  # lazy: keeps this service free of an import-time dependency on the SEO module

    if seo_policy.is_non_public_host(hostname):
        # localhost / *.local / *.test … can never be reached by customers and ownership of them cannot be proven in public DNS
        raise DomainVerificationError("این نام فقط برای آزمایش است و در اینترنت عمومی وجود ندارد؛ یک دامنهٔ واقعی (مثل shop.example.com) وارد کنید.")
    return hostname


def _is_releasable_unverified_claim(existing: StoreDomain) -> bool:
    """True only for an unverified, non-primary, non-retired custom domain claim.

    Verified domains, primary domains, retired domains, and platform/trial subdomains
    are NEVER eligible for automatic release or proof-based takeover.
    """
    return (
        existing.domain_type == StoreDomain.DomainType.CUSTOM_DOMAIN
        and existing.verification_status != StoreDomain.VerificationStatus.VERIFIED
        and existing.verified_at is None
        and not existing.is_primary
        and existing.retired_at is None
    )


def _claim_has_active_assist(existing: StoreDomain) -> bool:
    from apps.stores.models import DomainAssistRequest

    return existing.assist_requests.filter(status__in=DomainAssistRequest.ACTIVE_STATUSES).exists()


def _unverified_claim_ttl_hours() -> int:
    raw = getattr(settings, "RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS", DEFAULT_UNVERIFIED_CLAIM_TTL_HOURS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_UNVERIFIED_CLAIM_TTL_HOURS


def _unverified_claim_expired(existing: StoreDomain, *, now=None) -> bool:
    ttl_hours = _unverified_claim_ttl_hours()
    if ttl_hours <= 0:
        return False
    ref_now = now if now is not None else timezone.now()
    anchor = existing.verification_requested_at or existing.created_at
    if anchor is None:
        return False
    return (ref_now - anchor) >= timedelta(hours=ttl_hours)


def takeover_challenge_token(*, store: Store, hostname: str) -> str:
    """Deterministic, store-bound HMAC token proving live DNS ownership for taking over an unverified claim."""
    normalized = normalize_hostname(hostname)
    key = str(getattr(settings, "SECRET_KEY", "")).encode("utf-8")
    msg = f"rastisi-domain-takeover:v1:{store.pk}:{normalized}".encode("utf-8")
    return hmac.new(key, msg, hashlib.sha256).hexdigest()[:32]


def build_takeover_challenge(*, store: Store, hostname: str) -> dict:
    """Return the exact DNS TXT challenge a rightful owner must publish to take over an unverified claim."""
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc

    normalized = _normalize_or_raise(hostname)
    existing = StoreDomain.objects.filter(hostname=normalized).first()
    if existing is None:
        raise DomainVerificationError("این دامنه در حال حاضر توسط فروشگاه دیگری ثبت نشده است؛ می‌توانید آن را مستقیماً ثبت کنید.")
    if existing.store_id == store.pk:
        raise DomainVerificationError("این دامنه هم‌اکنون در فروشگاه خودتان ثبت شده است.")
    if not _is_releasable_unverified_claim(existing):
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی تأیید و ثبت شده است و قابل واگذاری نیست.")

    token = takeover_challenge_token(store=store, hostname=normalized)
    return {
        "hostname": normalized,
        "record_name": verification_record_name(normalized),
        "record_type": "TXT",
        "record_value": f"{TAKEOVER_VALUE_PREFIX}{token}",
        "token": token,
    }


@transaction.atomic
def claim_unverified_domain_with_proof(*, store: Store, hostname: str, actor, now=None) -> StoreDomain:
    """Proof-based takeover of an unverified custom-domain claim.

    Allows the legitimate DNS owner to prove control via a store-bound TXT record and take over
    an unverified claim held by another store without waiting for the TTL grace period or manual
    operator intervention. Verified, primary, retired, and platform domains are strictly protected.
    """
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc

    normalized = _normalize_or_raise(hostname)
    precheck = StoreDomain.objects.filter(hostname=normalized).first()
    if precheck is None:
        raise DomainVerificationError("این دامنه در حال حاضر توسط فروشگاه دیگری ثبت نشده است؛ می‌توانید آن را مستقیماً ثبت کنید.")
    if precheck.store_id == store.pk:
        raise DomainVerificationError("این دامنه هم‌اکنون در فروشگاه خودتان ثبت شده است.")
    if not _is_releasable_unverified_claim(precheck):
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی تأیید و ثبت شده است و قابل واگذاری نیست.")

    token = takeover_challenge_token(store=store, hostname=normalized)
    expected_value = f"{TAKEOVER_VALUE_PREFIX}{token}"
    lookup = txt_lookup(normalized, expected_value)
    remember_lookup(lookup)
    if not lookup.found:
        prefix = dns_simulation.SIMULATION_PREFIX if lookup.simulated else ""
        raise DomainVerificationError(prefix + TXT_RESULT_TEXT[lookup.status])

    ref_now = now if now is not None else timezone.now()
    existing = StoreDomain.objects.select_for_update().filter(hostname=normalized).first()
    if existing is not None:
        if existing.store_id == store.pk:
            raise DomainVerificationError("این دامنه هم‌اکنون در فروشگاه خودتان ثبت شده است.")
        if not _is_releasable_unverified_claim(existing):
            raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی تأیید و ثبت شده است و قابل واگذاری نیست.")
        prev_store = existing.store
        prev_status = existing.verification_status
        prev_pk = existing.pk
        record_audit_event(
            store=prev_store,
            actor=actor,
            action_code="store.custom_domain_unverified_claim_taken_over",
            object_type="StoreDomain",
            object_id=prev_pk,
            object_label=normalized,
            metadata={
                "previous_status": prev_status,
                "taken_over_by_store_id": store.pk,
                "method": "dns_txt_proof",
                "simulated": bool(lookup.simulated),
            },
        )
        existing.delete()

    try:
        domain = StoreDomain.objects.create(
            store=store,
            hostname=normalized,
            is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            verification_token=token,
            verification_requested_at=ref_now,
            verified_at=ref_now,
        )
    except IntegrityError as exc:
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی ثبت شده است.") from exc

    meta = {"proof_based_takeover": True}
    if lookup.simulated:
        meta["simulated"] = True
    record_audit_event(
        store=store,
        actor=actor,
        action_code="store.custom_domain_verified",
        object_type="StoreDomain",
        object_id=domain.pk,
        object_label=normalized,
        metadata=meta,
    )
    from apps.notifications.services import admin_events

    admin_events.domain_verification(domain, True)
    transaction.on_commit(lambda: _try_provision_email_sender(domain, actor=actor))
    return domain


@transaction.atomic
def request_custom_domain(*, store: Store, hostname: str, actor, now=None) -> StoreDomain:
    """اولین گام: ثبتِ خودِ دامنه، بدونِ هیچ تأییدی هنوز."""
    # گیتِ پلن در لایه‌ی سرویس (پنلِ فروشگاه و پورتالِ مالک هر دو از اینجا عبور می‌کنند). grandfathering: اشتراک‌هایِ نسخه‌هایِ
    # منتشرشده پیش از ``enforced_from`` و فروشگاهِ بدونِ اشتراک همچنان مجازند (fail-open)؛ دامنه‌هایِ موجود هرگز حذف نمی‌شوند.
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc
    normalized = _normalize_or_raise(hostname)

    reclaimed_stale = False
    existing = StoreDomain.objects.select_for_update().filter(hostname=normalized).first()
    if existing is not None:
        if (
            existing.store_id != store.pk
            and _is_releasable_unverified_claim(existing)
            and not _claim_has_active_assist(existing)
            and _unverified_claim_expired(existing, now=now)
        ):
            ref_now = now if now is not None else timezone.now()
            anchor = existing.verification_requested_at or existing.created_at
            age_hours = round((ref_now - anchor).total_seconds() / 3600.0, 2) if anchor else None
            record_audit_event(
                store=existing.store,
                actor=actor,
                action_code="store.custom_domain_unverified_claim_released",
                object_type="StoreDomain",
                object_id=existing.pk,
                object_label=normalized,
                metadata={
                    "reason": "stale_unverified_claim_expired",
                    "previous_status": existing.verification_status,
                    "released_for_store_id": store.pk,
                    "claim_age_hours": age_hours,
                    "grace_hours": _unverified_claim_ttl_hours(),
                },
            )
            existing.delete()
            reclaimed_stale = True
        else:
            raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی ثبت شده است.")

    try:
        domain = StoreDomain.objects.create(
            store=store, hostname=normalized, is_primary=False,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verification_status=StoreDomain.VerificationStatus.UNVERIFIED,
        )
    except IntegrityError as exc:
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» قبلاً در راستیسی ثبت شده است.") from exc

    record_audit_event(
        store=store, actor=actor, action_code="store.custom_domain_requested",
        object_type="StoreDomain", object_id=domain.pk, object_label=normalized,
        metadata={"reclaimed_stale_unverified": True} if reclaimed_stale else None,
    )
    transaction.on_commit(lambda: _try_provision_email_sender(domain, actor=actor))
    return domain


@transaction.atomic
def begin_dns_verification(*, domain: StoreDomain, actor) -> StoreDomain:
    """توکنِ تأیید تازه می‌سازد و دامنه را به ``PENDING`` می‌برد — تاجر باید
    یک رکوردِ TXT به نامِ ``verification_record_name(domain.hostname)`` با
    مقدارِ ``rastisi-verify={token}`` در DNS خودش اضافه کند."""
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("فقط دامنه‌ی اختصاصی نیازِ تأییدِ DNS دارد.")
    if domain.verification_status == StoreDomain.VerificationStatus.VERIFIED:
        raise DomainVerificationError("این دامنه از قبل تأییدشده است.")

    locked = StoreDomain.objects.select_for_update().get(pk=domain.pk)
    locked.verification_token = secrets.token_hex(16)
    locked.verification_status = StoreDomain.VerificationStatus.PENDING
    locked.verification_requested_at = timezone.now()
    locked.save(update_fields=[
        "verification_token", "verification_status", "verification_requested_at", "updated_at",
    ])
    if getattr(settings, "RASTISI_DNS_MONITOR_ENABLED", False):
        from apps.stores.services import domain_monitor_service  # lazy: the monitor imports this module

        domain_monitor_service.start_monitoring(locked)
    return locked


from apps.stores.services.ownership_lookup import (  # noqa: E402  (the result types and wording live in their own module; re-exported here)
    TXT_FOUND, TXT_MISSING, TXT_PENDING, TXT_RESULT_TEXT, TXT_UNAVAILABLE, TXT_WRONG_VALUE, TxtLookup, remember_lookup,  # noqa: F401
)

_SIMULATED_TO_STATUS = {
    dns_simulation.TXT_CORRECT: TXT_FOUND, dns_simulation.TXT_MISSING: TXT_MISSING, dns_simulation.TXT_WRONG: TXT_WRONG_VALUE,
    dns_simulation.TXT_PENDING: TXT_PENDING, dns_simulation.TXT_UNAVAILABLE: TXT_UNAVAILABLE,
}


def _txt_lookup_real(hostname: str, expected_value: str) -> TxtLookup:
    """جستوجویِ واقعیِ DNS — هرگز استثنا به بیرون نمیاندازد. نتیجه دقیق دسته‌بندی می‌شود: نبودنِ رکورد با خطای سرویس DNS یکی نیست."""
    record_name = verification_record_name(hostname)
    try:
        answers = dns.resolver.resolve(record_name, "TXT", lifetime=DNS_LOOKUP_TIMEOUT_SECONDS)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return TxtLookup(TXT_MISSING)
    except (dns.exception.DNSException, OSError):
        return TxtLookup(TXT_UNAVAILABLE)

    seen = False
    for rdata in answers:
        seen = True
        # هر رشتهی TXT ممکن است به چند بخشِ رشتهای تکهتکه شده باشد
        # (محدودیتِ ۲۵۵ نویسهایِ هر رشته در پروتکلِ DNS)؛ باید بهمبچسبانیم.
        value = b"".join(rdata.strings).decode("utf-8", errors="replace")
        if value.strip() == expected_value:
            return TxtLookup(TXT_FOUND)
    return TxtLookup(TXT_WRONG_VALUE if seen else TXT_MISSING)


_last_real_lookup: ContextVar = ContextVar("rastisi_last_txt_lookup", default=None)  # how the REAL hook ended (set only by the real hook)


def _txt_records_match(hostname: str, expected_value: str) -> bool:
    """The REAL DNS hook (tests replace it). It remembers how the lookup ended so the caller can tell «missing» from «wrong» from «no answer»."""
    lookup = _txt_lookup_real(hostname, expected_value)
    _last_real_lookup.set(lookup)
    return lookup.found


def txt_lookup(hostname: str, expected_value: str) -> TxtLookup:
    """ONE ownership lookup, in the process's DNS mode. In the simulated preview NOTHING is queried: the answer is the active scenario."""
    if dns_verification_mode.is_simulated():
        return TxtLookup(_SIMULATED_TO_STATUS[dns_simulation.txt_scenario()], simulated=True)
    _last_real_lookup.set(None)
    found = _txt_records_match(hostname, expected_value)
    seen = _last_real_lookup.get()
    if found:
        return TxtLookup(TXT_FOUND)
    return seen if seen is not None else TxtLookup(TXT_MISSING)


@transaction.atomic
def verify_ownership(*, domain: StoreDomain, actor) -> TxtLookup:
    """One ownership check: look the TXT record up (really, or in the simulated preview) and become ``VERIFIED`` only when it is found with
    the right value. Every other outcome changes nothing and says WHICH it was (missing, wrong value, pending, resolver unavailable), so the
    screen can tell the truth. A simulated «found» is audited as simulated and can only happen where simulation is allowed at all."""
    if domain.verification_status != StoreDomain.VerificationStatus.PENDING or not domain.verification_token:
        raise DomainVerificationError("این دامنه هنوز درخواستِ تأییدی ثبت نکرده است.")

    expected_value = f"{VERIFICATION_VALUE_PREFIX}{domain.verification_token}"
    lookup = txt_lookup(domain.hostname, expected_value)
    remember_lookup(lookup)
    if not lookup.found:
        if lookup.status in (TXT_MISSING, TXT_WRONG_VALUE) and not lookup.simulated:
            from apps.notifications.services import admin_events

            admin_events.domain_verification(domain, False)
        return lookup

    locked = StoreDomain.objects.select_for_update().get(pk=domain.pk)
    locked.verification_status = StoreDomain.VerificationStatus.VERIFIED
    locked.verified_at = timezone.now()
    locked.save(update_fields=["verification_status", "verified_at", "updated_at"])

    record_audit_event(
        store=locked.store, actor=actor, action_code="store.custom_domain_verified",
        object_type="StoreDomain", object_id=locked.pk, object_label=locked.hostname,
        metadata={"simulated": True} if lookup.simulated else None,
    )
    from apps.notifications.services import admin_events

    admin_events.domain_verification(locked, True)
    _try_provision_email_sender(locked, actor=actor)
    return lookup


def check_dns_verification(*, domain: StoreDomain, actor) -> bool:
    """تأییدِ DNS؛ فقط در صورتِ یافتنِ رکوردِ TXT درست، ``VERIFIED`` میشود و True برمیگرداند. (جزئیاتِ نتیجه: ``verify_ownership``)"""
    return verify_ownership(domain=domain, actor=actor).found


def _try_provision_email_sender(domain: StoreDomain, *, actor) -> None:
    """Kick off automatic email-sender-identity provisioning for this domain (Section: mandatory
    custom-domain email policy). Deferred import avoids a hard dependency cycle at module load time;
    failures here must never break domain verification itself."""
    try:
        from apps.notifications.mail.provisioning_service import on_domain_verified

        on_domain_verified(domain, actor=actor)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).exception("email sender provisioning hook failed after domain verification")


@dataclass(frozen=True)
class SslConnectionCheck:
    """نتیجه‌ی «تستِ نهاییِ اتصال» — یک تشخیصِ صرفِ خواندنی، هیچ فیلدی از
    ``StoreDomain`` را تغییر نمی‌دهد (فعال‌سازی همچنان فقط از طریقِ
    ``activate_custom_domain`` انجام می‌شود، نه بر اساسِ نتیجه‌ی این تابع).

    ``error`` is a fixed, customer-safe message; ``category`` / ``detail`` are for operators only
    (``detail`` may name internal addresses and must never be rendered to a customer)."""

    reachable: bool
    certificate_expires_at: datetime | None
    error: str
    category: str = ""
    detail: str = ""
    fingerprint_sha256: str = ""


def check_ssl_connection(hostname: str, policy: "netsafe.ProbePolicy | None" = None) -> SslConnectionCheck:
    """Verified HTTPS handshake through the shared safe-network boundary (``netsafe``).

    The customer-controlled hostname is resolved once, every address must be public, the socket is opened to the validated IP
    (no re-resolution, so no DNS rebinding), SNI and certificate-hostname verification stay on, and no exception text is returned
    to callers. Never raises.

    In the simulated preview NO connection is made: the answer is the active scenario (``dns_simulation``)."""
    if dns_verification_mode.is_simulated():
        ready = dns_simulation.tls_ready()
        return SslConnectionCheck(reachable=ready, certificate_expires_at=None, error="" if ready else "simulated: HTTPS is not ready (preview scenario)")
    result = netsafe.probe_tls(hostname, policy)
    return SslConnectionCheck(
        reachable=result.reachable,
        certificate_expires_at=result.certificate_expires_at,
        error=result.public_error,
        category=result.category,
        detail=result.detail,
        fingerprint_sha256=result.fingerprint_sha256,
    )


@dataclass(frozen=True)
class DnsRoutingCheck:
    """Result of checking whether the customer hostname points to RastiSi."""

    configured: bool
    connected: bool
    expected_a_targets: tuple[str, ...]
    observed_a_targets: tuple[str, ...]
    expected_cname: str
    observed_cname: str
    error: str


@dataclass(frozen=True)
class DomainReadinessCheck:
    """Combined persisted DNS-routing + TLS readiness result."""

    routing: DnsRoutingCheck
    tls: SslConnectionCheck | None

    @property
    def ready(self) -> bool:
        return bool(self.routing.connected and self.tls and self.tls.reachable)


def custom_domain_connection_instructions(hostname: str) -> dict:
    """Return the validated, centrally configured A/AAAA/CNAME values safe to show merchants."""
    from apps.stores.services.connection_targets import load_connection_targets

    targets = load_connection_targets()
    return {
        "hostname": hostname,
        "a_targets": targets.a_targets,
        "aaaa_targets": targets.aaaa_targets,
        "cname_target": targets.cname_target,
        "configured": targets.configured,
        "platform_errors": targets.errors,
    }


def _resolve_record_strings(hostname: str, record_type: str) -> tuple[str, ...]:
    answers = dns.resolver.resolve(
        hostname, record_type, lifetime=DNS_LOOKUP_TIMEOUT_SECONDS
    )
    values = []
    for answer in answers:
        if record_type == "CNAME":
            target = getattr(answer, "target", answer)
            value = str(target).strip().lower().rstrip(".")
        else:
            value = str(answer).strip()
        if value:
            values.append(value)
    return tuple(sorted(set(values)))


def check_dns_routing(hostname: str) -> DnsRoutingCheck:
    """Check A/CNAME against the deployment's declared RastiSi targets. In the simulated preview NO lookup is made (``dns_simulation``)."""
    instructions = custom_domain_connection_instructions(hostname)
    expected_a = tuple(instructions["a_targets"])
    expected_cname = instructions["cname_target"]
    if dns_verification_mode.is_simulated() and instructions["configured"]:
        connected = dns_simulation.routing_connected()
        return DnsRoutingCheck(
            configured=True, connected=connected, expected_a_targets=expected_a,
            observed_a_targets=expected_a[:1] if connected and expected_a else (), expected_cname=expected_cname,
            observed_cname=expected_cname if connected and not expected_a else "", error="",
        )
    if not instructions["configured"]:
        return DnsRoutingCheck(
            configured=False,
            connected=False,
            expected_a_targets=expected_a,
            observed_a_targets=(),
            expected_cname=expected_cname,
            observed_cname="",
            error="custom-domain routing targets are not configured",
        )

    observed_a = ()
    observed_cname = ""
    errors = []

    if expected_a:
        try:
            observed_a = _resolve_record_strings(hostname, "A")
        except (dns.exception.DNSException, OSError) as exc:
            errors.append(f"A: {exc}")

    if expected_cname:
        try:
            cname_values = _resolve_record_strings(hostname, "CNAME")
            observed_cname = cname_values[0] if cname_values else ""
        except (dns.exception.DNSException, OSError) as exc:
            errors.append(f"CNAME: {exc}")

    connected = bool(
        set(observed_a).intersection(expected_a)
        or (expected_cname and observed_cname == expected_cname)
    )
    return DnsRoutingCheck(
        configured=True,
        connected=connected,
        expected_a_targets=expected_a,
        observed_a_targets=observed_a,
        expected_cname=expected_cname,
        observed_cname=observed_cname,
        error="; ".join(errors),
    )


def refresh_custom_domain_readiness(*, domain: StoreDomain, actor) -> DomainReadinessCheck:
    """Run real routing/TLS checks and persist their operational state."""
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("بررسی اتصال فقط برای دامنه‌ی اختصاصی انجام می‌شود.")
    if domain.verification_status != StoreDomain.VerificationStatus.VERIFIED:
        raise DomainVerificationError("ابتدا مالکیت دامنه را با رکورد TXT تأیید کنید.")

    routing = check_dns_routing(domain.hostname)
    tls_result = check_ssl_connection(domain.hostname) if routing.connected else None
    checked_at = timezone.now()

    with transaction.atomic():
        locked = StoreDomain.objects.select_for_update().get(pk=domain.pk)
        locked.routing_status = (
            StoreDomain.RoutingStatus.CONNECTED
            if routing.connected
            else StoreDomain.RoutingStatus.NOT_CONNECTED
        )
        locked.routing_checked_at = checked_at

        if tls_result is None:
            locked.tls_status = StoreDomain.TlsStatus.UNCHECKED
            locked.tls_checked_at = None
            locked.tls_certificate_expires_at = None
        else:
            locked.tls_status = (
                StoreDomain.TlsStatus.READY
                if tls_result.reachable
                else StoreDomain.TlsStatus.NOT_READY
            )
            locked.tls_checked_at = checked_at
            locked.tls_certificate_expires_at = tls_result.certificate_expires_at

        locked.save(update_fields=[
            "routing_status",
            "routing_checked_at",
            "tls_status",
            "tls_checked_at",
            "tls_certificate_expires_at",
            "updated_at",
        ])

    record_audit_event(
        store=domain.store,
        actor=actor,
        action_code="store.custom_domain_readiness_checked",
        object_type="StoreDomain",
        object_id=domain.pk,
        object_label=domain.hostname,
        after={
            "routing_connected": routing.connected,
            "tls_ready": bool(tls_result and tls_result.reachable),
        },
    )
    return DomainReadinessCheck(routing=routing, tls=tls_result)


def custom_domain_is_ready_for_activation(domain: StoreDomain) -> bool:
    """Require a recent successful routing + TLS check before activation."""
    if (
        domain.routing_status != StoreDomain.RoutingStatus.CONNECTED
        or domain.tls_status != StoreDomain.TlsStatus.READY
        or domain.routing_checked_at is None
        or domain.tls_checked_at is None
    ):
        return False

    max_age = max(
        1,
        int(
            getattr(
                settings,
                "RASTISI_CUSTOM_DOMAIN_READINESS_MAX_AGE_SECONDS",
                900,
            )
        ),
    )
    now = timezone.now()
    return (
        (now - domain.routing_checked_at).total_seconds() <= max_age
        and (now - domain.tls_checked_at).total_seconds() <= max_age
    )


ACTIVATION_STEP_UP_ACTION = "custom_domain_activate"
ACTIVATION_GRANT_TTL = timedelta(minutes=10)


def activation_step_up_target(store: Store, domain: StoreDomain) -> str:
    """The OTP is bound to this exact (store, domain): verifying one domain never authorizes another (or another store)."""
    return f"{store.public_id}:{domain.pk}"


#: The only authorization reference an activation grant may carry. Anything else (for example the reference an older version used when the OTP could be configured away) is refused.
GRANT_REFERENCE_OTP = "otp_step_up"


def _require_current_owner(actor, store: Store) -> None:
    """The actor must be, RIGHT NOW, an ACTIVE owner of ``store``: a revoked, invited, non-owner or foreign membership, or a platform
    superuser without a membership, cannot give the final confirmation of a customer's public domain."""
    from apps.stores.models import StoreMembership

    pk = getattr(actor, "pk", None)
    if pk is None or not StoreMembership.objects.filter(
        store=store, user_id=pk, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE,
    ).exists():
        raise DomainVerificationError("فقط مالکِ فعلیِ فروشگاه می‌تواند دامنهٔ اختصاصی را فعال کند.")


def revoke_activation_grants(domain: StoreDomain) -> int:
    from apps.stores.models import DomainActivationGrant

    return DomainActivationGrant.objects.filter(domain=domain, consumed_at__isnull=True, revoked_at__isnull=True).update(revoked_at=timezone.now())


def issue_activation_grant(request, *, store: Store, domain: StoreDomain, actor):
    """Turn the owner's verified step-up (OTP) into a durable, single-use grant for exactly this store and domain.

    Called ONLY by the owner-facing views after the OTP of the current session was verified for this (store, domain). The
    verification is consumed here, so it cannot be replayed for a second activation. No staff, scheduler or provisioning code path
    calls this function (enforced by a source-scan test), and a grant cannot be created without an authenticated actor.
    """
    from apps.portal.services import step_up_service
    from apps.stores.models import DomainActivationGrant

    if not getattr(actor, "is_authenticated", False) or domain.store_id != store.pk:
        raise DomainVerificationError("تأیید نهایی برای این دامنه معتبر نیست.")
    _require_current_owner(actor, store)
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN or domain.retired_at is not None:
        raise DomainVerificationError("این دامنه قابلِ فعال‌سازی نیست.")
    # No configuration can waive this: the owner's OTP for exactly this (store, domain) was verified in this session and is consumed here.
    if not step_up_service.consume_verified(request, action=ACTIVATION_STEP_UP_ACTION, target=activation_step_up_target(store, domain)):
        raise DomainVerificationError("تأییدِ نهایی با کدِ پیامکی انجام نشده یا منقضی شده است.")
    with transaction.atomic():
        revoke_activation_grants(domain)
        return DomainActivationGrant.objects.create(
            store=store, domain=domain, hostname=domain.hostname, actor=actor, reference=GRANT_REFERENCE_OTP,
            expires_at=timezone.now() + ACTIVATION_GRANT_TTL,
        )


@transaction.atomic
def activate_custom_domain(*, store: Store, domain: StoreDomain, actor, grant=None) -> StoreDomain:
    """دامنه‌ی اختصاصیِ تأییدشده را دامنه‌ی اصلیِ فروشگاه می‌کند.

    اگر دامنه‌ی اصلیِ قبلی ``PLATFORM_SUBDOMAIN`` باشد، آن نام دائمی متعلق به همان Store باقی می‌ماند (فقط ``is_primary`` برداشته
    می‌شود) تا Middleware بتواند صفحات عمومی آن را به دامنه‌ی اختصاصی جدید هدایت کند و ``/admin-portal/`` همچنان روی میزبان
    RastiSi قابل استفاده باشد. دامنه‌ی آزمایشی تصادفی و دامنه‌ی اختصاصیِ قدیمی در صورت جایگزینی بازنشسته می‌شوند.

    Requires a ``DomainActivationGrant``: a database row proving the OWNER passed the step-up for exactly this store and domain.
    It is re-read and consumed here under row locks (bound to store, domain, hostname and actor; unexpired, unrevoked, never reused).
    A constructed object, a stale grant, a reused grant or staff permissions cannot satisfy it. Every other precondition is re-read
    from the locked rows (ownership, tenant, type, verification, retirement, suspension, store status, readiness freshness).
    """
    from apps.stores.models import DomainActivationGrant
    from apps.stores.resolution import domain_is_suspended

    if not isinstance(grant, DomainActivationGrant) or grant.pk is None:
        raise DomainVerificationError("فعال‌سازی دامنه نیازمند تأییدِ نهاییِ مالک است.")

    locked_domain = StoreDomain.objects.select_for_update().get(pk=domain.pk)
    locked_store = Store.objects.select_for_update().get(pk=store.pk)
    locked_grant = DomainActivationGrant.objects.select_for_update().filter(pk=grant.pk).first()
    now = timezone.now()

    if locked_domain.store_id != locked_store.pk:
        raise DomainVerificationError("این دامنه متعلق به این فروشگاه نیست.")
    if (
        locked_grant is None or locked_grant.consumed_at is not None or locked_grant.revoked_at is not None
        or locked_grant.expires_at <= now or locked_grant.store_id != locked_store.pk or locked_grant.domain_id != locked_domain.pk
        or locked_grant.hostname != locked_domain.hostname or locked_grant.actor_id is None or locked_grant.actor_id != getattr(actor, "pk", None)
    ):
        raise DomainVerificationError("تأییدِ نهایی برای این دامنه معتبر نیست؛ دوباره با کدِ پیامکی تأیید کنید.")
    if locked_grant.reference != GRANT_REFERENCE_OTP:
        raise DomainVerificationError("تأییدِ نهایی برای این دامنه معتبر نیست؛ دوباره با کدِ پیامکی تأیید کنید.")
    _require_current_owner(actor, locked_store)      # re-validated at consumption, under the locks: a membership revoked meanwhile cannot activate
    if locked_domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("فقط دامنه‌ی اختصاصیِ تأییدشده قابلِ فعال‌سازی است.")
    if locked_domain.retired_at is not None:
        raise DomainVerificationError("این دامنه بازنشسته شده و قابلِ فعال‌سازی نیست.")
    if locked_domain.verification_status != StoreDomain.VerificationStatus.VERIFIED:
        raise DomainVerificationError("این دامنه هنوز تأیید نشده؛ ابتدا تأییدِ DNS را کامل کنید.")
    if domain_is_suspended(locked_domain):
        raise DomainVerificationError("این دامنه تعلیق یا قطع شده است و قابلِ فعال‌سازی نیست.")
    if locked_store.status in (Store.Status.SUSPENDED, Store.Status.CLOSED):
        raise DomainVerificationError("فروشگاه فعال نیست؛ فعال‌سازیِ دامنه ممکن نیست.")
    if not custom_domain_is_ready_for_activation(locked_domain):
        raise DomainVerificationError(
            "دامنه هنوز آماده‌ی فعال‌سازی نیست؛ ابتدا «بررسی اتصال و SSL» را با موفقیت کامل کنید."
        )

    locked_grant.consumed_at = now
    locked_grant.save(update_fields=["consumed_at", "updated_at"])

    old_primary = StoreDomain.objects.select_for_update().filter(store=locked_store, is_primary=True).first()
    if old_primary is not None and old_primary.pk != locked_domain.pk:
        old_primary.is_primary = False
        update_fields = ["is_primary", "updated_at"]
        if old_primary.domain_type == StoreDomain.DomainType.PLATFORM_SUBDOMAIN:
            old_primary.retired_at = None
        else:
            old_primary.retired_at = now
            update_fields.append("retired_at")
        old_primary.save(update_fields=update_fields)

    locked_domain.is_primary = True
    locked_domain.save(update_fields=["is_primary", "updated_at"])

    record_audit_event(
        store=locked_store, actor=actor, action_code="store.custom_domain_activated",
        object_type="StoreDomain", object_id=locked_domain.pk, object_label=locked_domain.hostname,
        before={"old_primary": old_primary.hostname if old_primary else None},
        after={"hostname": locked_domain.hostname, "grant": str(locked_grant.grant_id), "authorization": locked_grant.reference},
    )
    _try_provision_email_sender(locked_domain, actor=actor)
    return locked_domain


# ---------------------------------------------------------------------------------------------------------------------------
# One «check my connection» step for the seller panel
# ---------------------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class DomainAdvanceResult:
    """What ONE «check status» press did. ``outcome`` is one of:

    * ``txt_issued``        — the ownership record was generated (nothing was queried yet)
    * ``txt_missing``       — a real lookup found no TXT record at the verification name
    * ``txt_wrong_value``   — a TXT record exists at the name but its value is not the one issued
    * ``txt_pending``       — (simulated preview only) the record is published but not visible yet
    * ``txt_unavailable``   — the DNS resolver gave no answer: the check could not be made (this says nothing about the record)
    * ``verified_only``     — ownership just got verified but the DNS/HTTPS check could not run (see ``routing``)
    * ``routing_unconfigured`` — the platform operator has not declared the A/CNAME targets: nothing the seller can do
    * ``routing_pending``   — A/CNAME does not reach RastiSi yet
    * ``tls_pending``       — DNS reaches RastiSi, HTTPS is not ready yet
    * ``ready``             — DNS + HTTPS are ready: only the owner-level activation (Step-Up) is left
    * ``active``            — nothing to do, the domain is already the shop's main address
    """

    outcome: str
    ownership_just_verified: bool = False
    routing: DnsRoutingCheck | None = None
    tls: SslConnectionCheck | None = None
    #: True when the answer came from the simulated preview, not from the real DNS: every message built from this result must say so
    simulated: bool = False


_TXT_OUTCOMES = {TXT_MISSING: "txt_missing", TXT_WRONG_VALUE: "txt_wrong_value", TXT_PENDING: "txt_pending", TXT_UNAVAILABLE: "txt_unavailable"}


def advance_domain_connection(*, domain: StoreDomain, actor) -> DomainAdvanceResult:
    """Do, in order and stopping at the first thing only the seller or the platform can fix, whatever the domain's CURRENT state needs:
    issue the TXT record → verify it → check DNS (A/CNAME) → check HTTPS. It only chains the existing checked functions (the same
    ones the owner portal uses); it never activates a domain (activation stays behind the owner-level Step-Up) and never marks anything
    verified by itself — ``check_dns_verification`` still has to find the real TXT record."""
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("فقط دامنه‌ی اختصاصی بررسی اتصال دارد.")
    if domain.is_primary and domain.verification_status == StoreDomain.VerificationStatus.VERIFIED:
        return DomainAdvanceResult(outcome="active")

    just_verified = False
    if domain.verification_status in (StoreDomain.VerificationStatus.UNVERIFIED, StoreDomain.VerificationStatus.FAILED):
        domain = begin_dns_verification(domain=domain, actor=actor)
        return DomainAdvanceResult(outcome="txt_issued")
    if domain.verification_status == StoreDomain.VerificationStatus.PENDING:
        lookup = verify_ownership(domain=domain, actor=actor)
        if not lookup.found:
            return DomainAdvanceResult(outcome=_TXT_OUTCOMES[lookup.status], simulated=lookup.simulated)
        just_verified = True
        domain.refresh_from_db()

    result = refresh_custom_domain_readiness(domain=domain, actor=actor)
    if not result.routing.configured:
        outcome = "routing_unconfigured"
    elif not result.routing.connected:
        outcome = "routing_pending"
    elif not (result.tls and result.tls.reachable):
        outcome = "tls_pending"
    else:
        outcome = "ready"
    return DomainAdvanceResult(outcome=outcome, ownership_just_verified=just_verified, routing=result.routing, tls=result.tls,
                               simulated=dns_verification_mode.is_simulated())
