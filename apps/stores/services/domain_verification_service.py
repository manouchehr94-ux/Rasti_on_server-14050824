"""دامنه‌ی اختصاصیِ اختیاری (Section 12) — چهارمین مفهومِ متمایز §3.6-3.7
(جدا از نامِ نمایشی، نامِ دائمی روی rastisi.ir، و میزبانِ راستیسی).

رکورد TXT معتبر مالکیت را در دورهٔ جاری ثبت می‌کند و وضعیت دامنه را به
``PROVED`` می‌رساند. برای رسیدن به ``VERIFIED`` و انتشار عمومی، بررسی آمادگی
و تأیید نهایی مالک با کد یک‌بارمصرف لازم است. شکست بررسی TXT دامنه را در
وضعیت ``PENDING`` نگه می‌دارد."""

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
from django.db import IntegrityError, models, transaction
from django.utils import timezone

from apps.core.services.audit_service import record_audit_event
from apps.stores.hostnames import is_rastisi_owned_hostname, normalize_hostname
from apps.stores.models import Store, StoreDomain
from apps.stores.services import dns_simulation, dns_verification_mode, netsafe, ownership_lookup

VERIFICATION_RECORD_PREFIX = "_rastisi-verify"
VERIFICATION_VALUE_PREFIX = "rastisi-verify="
TAKEOVER_VALUE_PREFIX = "rastisi-verify-takeover="
from . import domain_history as history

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


DEFAULT_VERIFICATION_TOKEN_TTL_HOURS = 72
DEFAULT_TAKEOVER_CHALLENGE_TTL_HOURS = 24


def _hash_challenge_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _challenge_actor_matches(challenge, actor) -> bool:
    """Enforce exact actor binding on DomainOwnershipChallenge.

    If a challenge was issued for a specific user (actor_id is not None), only
    that exact user may consume it. If issued without a user (actor_id is None),
    only an unattributed system call (actor=None) may consume it.
    """
    actor_id = getattr(actor, "pk", None)
    return challenge.actor_id == actor_id


def _is_releasable_unverified_claim(existing: StoreDomain) -> bool:
    """True only for an active, unverified, non-primary, non-retired custom-domain reservation.

    Verified domains, primary domains, permanently retired domains, already-released
    reservations, and platform/trial subdomains are NEVER eligible for release or takeover.
    """
    return (
        existing.domain_type == StoreDomain.DomainType.CUSTOM_DOMAIN
        and not existing.ownership_proved
        and existing.verified_at is None
        and not existing.is_primary
        and existing.retired_at is None
        and existing.released_at is None
    )


def _claim_has_active_assist(existing: StoreDomain) -> bool:
    from apps.stores.models import DomainAssistRequest

    return existing.assist_requests.filter(status__in=DomainAssistRequest.ACTIVE_STATUSES).exists()


def _claim_has_active_edge_operation(existing: StoreDomain) -> bool:
    from apps.stores.models import DomainOperation

    return existing.operations.filter(status__in=DomainOperation.ACTIVE_STATUSES).exists()


def _unverified_claim_ttl_hours() -> int:
    raw = getattr(settings, "RASTISI_UNVERIFIED_DOMAIN_CLAIM_TTL_HOURS", DEFAULT_UNVERIFIED_CLAIM_TTL_HOURS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_UNVERIFIED_CLAIM_TTL_HOURS


def _verification_token_ttl_hours() -> int:
    raw = getattr(settings, "RASTISI_VERIFICATION_TOKEN_TTL_HOURS", DEFAULT_VERIFICATION_TOKEN_TTL_HOURS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_VERIFICATION_TOKEN_TTL_HOURS


def _takeover_challenge_ttl_hours() -> int:
    raw = getattr(settings, "RASTISI_TAKEOVER_CHALLENGE_TTL_HOURS", DEFAULT_TAKEOVER_CHALLENGE_TTL_HOURS)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TAKEOVER_CHALLENGE_TTL_HOURS


def _unverified_claim_expired(existing: StoreDomain, *, now=None) -> bool:
    ttl_hours = _unverified_claim_ttl_hours()
    if ttl_hours <= 0:
        return False
    ref_now = now if now is not None else timezone.now()
    # Immutable reservation creation anchor: refreshing a TXT verification token
    # rotates verification_requested_at / verification_expires_at ONLY and MUST
    # NOT extend the original unverified reservation TTL.
    anchor = existing.created_at
    if anchor is None:
        return False
    return (ref_now - anchor) >= timedelta(hours=ttl_hours)


def _verification_token_expired(domain: StoreDomain, *, now=None) -> bool:
    ref_now = now if now is not None else timezone.now()
    if domain.verification_expires_at is not None:
        return ref_now >= domain.verification_expires_at
    ttl_hours = _verification_token_ttl_hours()
    if ttl_hours <= 0 or domain.verification_requested_at is None:
        return False
    return (ref_now - domain.verification_requested_at) >= timedelta(hours=ttl_hours)


def _release_unverified_reservation_locked(
    existing: StoreDomain,
    *,
    actor,
    reason: str,
    action_code: str,
    ref_now,
    registry, locked,
    extra_metadata: dict | None = None,
) -> None:
    """Close the period and remove only its operational projection."""
    previous_status = existing.verification_status
    history.close(existing, actor, reason, ref_now, registry, locked)
    meta = {"reason": reason, "previous_status": previous_status}
    if extra_metadata:
        meta.update(extra_metadata)
    record_audit_event(
        store=existing.store,
        actor=actor,
        action_code=action_code,
        object_type="StoreDomain",
        object_id=existing.pk,
        object_label=existing.hostname,
        metadata=meta,
    )


@dataclass(frozen=True)
class TakeoverChallenge:
    challenge_id: int
    hostname: str
    record_name: str
    expected_value: str
    token: str
    expires_at: object


def _invalidate_active_challenges_locked(*, hostname: str, ref_now, exclude_pk: int | None = None, store: Store | None = None) -> None:
    """Invalidate active DomainOwnershipChallenge rows in deterministic ascending-PK lock order.

    Caller MUST already hold the active StoreDomain lock for ``hostname`` inside ``transaction.atomic()``.
    """
    from apps.stores.models import DomainOwnershipChallenge

    qs = DomainOwnershipChallenge.objects.select_for_update().filter(
        hostname=hostname,
        consumed_at__isnull=True,
        invalidated_at__isnull=True,
    )
    if store is not None:
        qs = qs.filter(store=store, purpose=DomainOwnershipChallenge.Purpose.RECLAIM_UNVERIFIED)
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    pks = list(qs.order_by("pk").values_list("pk", flat=True))
    if pks:
        DomainOwnershipChallenge.objects.filter(pk__in=pks).update(invalidated_at=ref_now, updated_at=ref_now)


def build_takeover_challenge(*, store: Store, hostname: str, actor=None, now=None) -> TakeoverChallenge:
    """Issue a fresh, cryptographically random, single-use, time-limited DNS TXT
    challenge bound to ``(store, actor, normalized hostname, reclaim_unverified)``.

    Canonical lock order:
      1. Lock the registry and active ``StoreDomain`` row for ``hostname`` (``select_for_update(of=("self",))``)
      2. Lock & invalidate prior active ``DomainOwnershipChallenge`` rows in ascending PK order
      3. Persist the new challenge (SHA-256 hash only; raw token is never stored)
    """
    from apps.stores.models import DomainOwnershipChallenge
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc

    normalized = _normalize_or_raise(hostname)
    ref_now = now if now is not None else timezone.now()
    ttl_hours = max(1, _takeover_challenge_ttl_hours())
    expires_at = ref_now + timedelta(hours=ttl_hours)
    raw_token = secrets.token_hex(16)
    token_hash = _hash_challenge_token(raw_token)

    with transaction.atomic():
        # Lock the registry before the operational row to serialize
        # against concurrent challenge issuance, takeover consumption, TTL release,
        # and DomainAssistRequest creation.
        registry = history.lock_host(normalized)
        Store.objects.select_for_update(no_key=True).get(pk=store.pk)
        _require_current_owner(actor, store)
        existing = (
            StoreDomain.objects.select_for_update(of=("self",))
            .filter(hostname=normalized, released_at__isnull=True)
            .order_by("pk")
            .first()
        )
        if existing is None:
            raise DomainVerificationError(f"دامنه‌ی «{normalized}» در حال حاضر توسط فروشگاه دیگری رزرو نشده است.")
        if existing.store_id == store.pk:
            raise DomainVerificationError(f"دامنه‌ی «{normalized}» هم‌اکنون در همین فروشگاه ثبت شده است.")
        if not _is_releasable_unverified_claim(existing):
            raise DomainVerificationError(
                f"دامنه‌ی «{normalized}» قبلاً تأیید یا قفل شده است و امکان بازپس‌گیری خودکار آن وجود ندارد."
            )
        if _claim_has_active_assist(existing):
            raise DomainVerificationError(
                f"برای دامنه‌ی «{normalized}» یک درخواست کمک فعال در جریان است؛ فعلاً امکان بازپس‌گیری آن نیست."
            )
        if _claim_has_active_edge_operation(existing):
            raise DomainVerificationError(
                f"عملیات زیرساختی فعالی برای «{normalized}» در جریان است؛ فعلاً امکان آزادسازی آن نیست."
            )

        if history.blocked(*history.dependencies(existing)):
            raise DomainVerificationError("عملیات قبلی هنوز تعیین تکلیف نشده است.")
        source = history.current(existing, registry)
        # Canonical lock step 2: lock & invalidate prior active challenges in deterministic PK order
        _invalidate_active_challenges_locked(hostname=normalized, ref_now=ref_now, store=store)

        challenge = DomainOwnershipChallenge.objects.create(
            source_period=source,
            store=store,
            actor=actor if getattr(actor, "pk", None) else None,
            hostname=normalized,
            purpose=DomainOwnershipChallenge.Purpose.RECLAIM_UNVERIFIED,
            token_hash=token_hash,
            expires_at=expires_at,
        )
        history.event(source, "challenge_issued", actor)
        record_audit_event(
            store=store,
            actor=actor if getattr(actor, "pk", None) else None,
            action_code="store.custom_domain_takeover_challenge_issued",
            object_type="DomainOwnershipChallenge",
            object_id=challenge.pk,
            object_label=normalized,
            metadata={"expires_at": expires_at.isoformat()},
        )

    return TakeoverChallenge(
        challenge_id=challenge.pk,
        hostname=normalized,
        record_name=verification_record_name(normalized),
        expected_value=f"{TAKEOVER_VALUE_PREFIX}{raw_token}",
        token=raw_token,
        expires_at=expires_at,
    )


def claim_unverified_domain_with_proof(
    *,
    store: Store,
    hostname: str,
    actor,
    challenge_id: int | None = None,
    token: str | None = None,
    now=None,
) -> StoreDomain:
    """Reclaim an unverified custom-domain reservation held by another store
    after proving live DNS TXT control via a fresh, single-use, non-expired
    ``DomainOwnershipChallenge`` bound to ``(store, actor, hostname, purpose)``.

    External DNS lookup runs strictly OUTSIDE any database transaction. Only
    after DNS succeeds do we enter a short ``transaction.atomic()`` block using
    the canonical lock order:
      1. Lock the registry and active ``StoreDomain`` row for ``hostname``
      2. Lock relevant ``DomainOwnershipChallenge`` rows in ascending PK order
      3. Re-verify all challenge, actor, reservation, active-assist, and active-edge invariants
      4. Release into independent history (preserving history + fencing edge), create new ``StoreDomain``,
         consume winning challenge, invalidate competing challenges, and audit.
    """
    from apps.stores.models import DomainOwnershipChallenge
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc

    normalized = _normalize_or_raise(hostname)
    ref_now = now if now is not None else timezone.now()

    if not token or not isinstance(token, str):
        raise DomainVerificationError("توکن چالش مالکیت دامنه الزامی است.")

    token_hash = _hash_challenge_token(token)

    # Step 1 (outside transaction): validate challenge binding, actor binding & expiry
    qs = DomainOwnershipChallenge.objects.filter(
        purpose=DomainOwnershipChallenge.Purpose.RECLAIM_UNVERIFIED,
    )
    if challenge_id is not None:
        challenge = qs.filter(pk=challenge_id).first()
    else:
        challenge = qs.filter(token_hash=token_hash).first()

    if challenge is None:
        raise DomainVerificationError("چالش مالکیت دامنه معتبر نیست.")
    if challenge.store_id != store.pk:
        raise DomainVerificationError("این چالش متعلق به فروشگاه دیگری است.")
    if not _challenge_actor_matches(challenge, actor):
        raise DomainVerificationError("این چالش برای کاربر دیگری صادر شده است؛ با حساب خود چالش تازه‌ای دریافت کنید.")
    if challenge.hostname != normalized:
        raise DomainVerificationError("این چالش متعلق به نام میزبان دیگری است.")
    if challenge.consumed_at is not None:
        raise DomainVerificationError("این چالش قبلاً مصرف شده است و قابل استفاده مجدد نیست.")
    if challenge.invalidated_at is not None:
        raise DomainVerificationError("این چالش باطل شده است؛ چالش تازه‌ای دریافت کنید.")
    if ref_now >= challenge.expires_at:
        raise DomainVerificationError("مهلت چالش مالکیت دامنه منقضی شده است؛ چالش تازه‌ای دریافت کنید.")
    if not hmac.compare_digest(token_hash, challenge.token_hash):
        raise DomainVerificationError("توکن چالش مالکیت دامنه نامعتبر است.")

    _require_current_owner(actor, store)
    precheck = StoreDomain.objects.filter(hostname=normalized, released_at__isnull=True).first()
    if precheck is None:
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» رزرو فعالی برای بازپس‌گیری ندارد.")
    if precheck.store_id == store.pk:
        raise DomainVerificationError(f"دامنه‌ی «{normalized}» هم‌اکنون در همین فروشگاه ثبت شده است.")
    if not _is_releasable_unverified_claim(precheck):
        raise DomainVerificationError(
            f"دامنه‌ی «{normalized}» قبلاً تأیید یا قفل شده است و امکان بازپس‌گیری خودکار آن وجود ندارد."
        )
    if _claim_has_active_assist(precheck):
        raise DomainVerificationError(
            f"برای دامنه‌ی «{normalized}» یک درخواست کمک فعال در جریان است؛ فعلاً امکان بازپس‌گیری آن نیست."
        )
    if _claim_has_active_edge_operation(precheck):
        raise DomainVerificationError(
            f"عملیات زیرساختی فعالی برای «{normalized}» در جریان است؛ فعلاً امکان آزادسازی آن نیست."
        )

    # Step 2 (outside transaction): bounded DNS TXT lookup
    expected_value = f"{TAKEOVER_VALUE_PREFIX}{token}"
    lookup = txt_lookup(normalized, expected_value)
    remember_lookup(lookup)
    if not lookup.found:
        raise DomainVerificationError(ownership_lookup.describe_failure(lookup))

    # Step 3 (short transaction): canonical lock order (StoreDomain -> Challenges asc PK)
    with transaction.atomic():
        registry = history.lock_host(normalized)
        Store.objects.select_for_update(no_key=True).get(pk=store.pk)
        _require_current_owner(actor, store)
        existing = (
            StoreDomain.objects.select_for_update(of=("self",))
            .filter(hostname=normalized, released_at__isnull=True)
            .order_by("pk")
            .first()
        )
        if existing is None or existing.pk != precheck.pk or existing.store_id != precheck.store_id:
            raise DomainVerificationError("دورهٔ رزرو تغییر کرده است.")
        locked = history.dependencies(existing)
        source = history.current(existing, registry)
        locked_challenges = list(
            DomainOwnershipChallenge.objects.select_for_update()
            .filter(
                models.Q(pk=challenge.pk)
                | models.Q(hostname=normalized, consumed_at__isnull=True, invalidated_at__isnull=True)
            )
            .order_by("pk")
        )
        locked_challenge = next((c for c in locked_challenges if c.pk == challenge.pk), None)

        ref_now = now if now is not None else timezone.now()
        if (
            locked_challenge is None
            or locked_challenge.source_period_id != source.pk
            or locked_challenge.store_id != store.pk
            or not _challenge_actor_matches(locked_challenge, actor)
            or locked_challenge.hostname != normalized
            or locked_challenge.purpose != DomainOwnershipChallenge.Purpose.RECLAIM_UNVERIFIED
            or locked_challenge.consumed_at is not None
            or locked_challenge.invalidated_at is not None
            or ref_now >= locked_challenge.expires_at
            or not hmac.compare_digest(token_hash, locked_challenge.token_hash)
        ):
            raise DomainVerificationError("چالش مالکیت دامنه دیگر معتبر نیست؛ چالش تازه‌ای دریافت کنید.")

        if existing is None or existing.store_id == store.pk or not _is_releasable_unverified_claim(existing):
            raise DomainVerificationError(
                f"دامنه‌ی «{normalized}» دیگر واجد شرایط بازپس‌گیری نیست (ممکن است هم‌زمان ثبت یا تأیید شده باشد)."
            )
        if _claim_has_active_assist(existing):
            raise DomainVerificationError(
                f"برای دامنه‌ی «{normalized}» یک درخواست کمک فعال در جریان است؛ فعلاً امکان بازپس‌گیری آن نیست."
            )
        if _claim_has_active_edge_operation(existing):
            raise DomainVerificationError(
                f"عملیات زیرساختی فعالی برای «{normalized}» در جریان است؛ فعلاً امکان آزادسازی آن نیست."
            )

        _release_unverified_reservation_locked(
            existing, registry=registry, locked=locked,
            actor=actor,
            reason="proof_based_takeover",
            action_code="store.custom_domain_unverified_claim_taken_over",
            ref_now=ref_now,
            extra_metadata={
                "taken_over_by_store_id": store.pk,
                "challenge_id": locked_challenge.pk,
                "simulated": bool(lookup.simulated),
            },
        )

        try:
            domain = StoreDomain.objects.create(
                store=store,
                hostname=normalized,
                is_primary=False,
                domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
                verification_status=StoreDomain.VerificationStatus.PROVED,
            )
        except IntegrityError as exc:
            raise DomainVerificationError(f"دامنه‌ی «{normalized}» هم‌زمان توسط فروشگاه دیگری ثبت شد.") from exc

        period = history.current(domain, registry, actor)
        history.proof(period, actor, ref_now, lookup.simulated)
        consumed = history.event(source, "challenge_consumed", actor)
        history.event(period, "ownership_reclaimed", actor, correlation=consumed.correlation_id)
        locked_challenge.consumed_period = period
        locked_challenge.consumed_at = ref_now
        locked_challenge.consumed_domain = domain
        locked_challenge.save(update_fields=["consumed_at", "consumed_domain", "consumed_period", "updated_at"])

        other_active_ids = [
            c.pk for c in locked_challenges
            if c.pk != locked_challenge.pk and c.consumed_at is None and c.invalidated_at is None
        ]
        if other_active_ids:
            DomainOwnershipChallenge.objects.filter(pk__in=other_active_ids).update(
                invalidated_at=ref_now, updated_at=ref_now,
            )

        meta = {"proof_based_takeover": True, "challenge_id": locked_challenge.pk}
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


def release_expired_unverified_reservations(*, actor=None, now=None) -> list[StoreDomain]:
    """Release all expired, never-verified custom-domain reservations into independent history
    (only the projection is removed; assist requests, messages, consent, completion
    evidence, and audit history remain intact). Verified, primary, retired,
    platform, active-assist, and active-edge domains are never touched."""
    ref_now = now if now is not None else timezone.now()
    released = []
    candidates = list(
        StoreDomain.objects.filter(
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            verified_at__isnull=True,
            is_primary=False,
            retired_at__isnull=True,
            released_at__isnull=True,
        ).exclude(verification_status__in=[StoreDomain.VerificationStatus.VERIFIED, StoreDomain.VerificationStatus.PROVED])
        .order_by("pk")
        .values_list("pk", flat=True)
    )
    for pk in candidates:
        with transaction.atomic():
            registry = history.lock_id(pk)
            locked = StoreDomain.objects.select_for_update(of=("self",)).filter(pk=pk).first()
            if (
                locked is None
                or not _is_releasable_unverified_claim(locked)
                or _claim_has_active_assist(locked)
                or _claim_has_active_edge_operation(locked)
                or not _unverified_claim_expired(locked, now=ref_now)
            ):
                continue
            deps = history.dependencies(locked)
            if history.blocked(*deps):
                continue
            anchor = locked.created_at
            age_hours = round((ref_now - anchor).total_seconds() / 3600.0, 2) if anchor else None
            _release_unverified_reservation_locked(
                locked, registry=registry, locked=deps,
                actor=actor,
                reason="stale_unverified_claim_expired",
                action_code="store.custom_domain_unverified_claim_released",
                ref_now=ref_now,
                extra_metadata={
                    "claim_age_hours": age_hours,
                    "grace_hours": _unverified_claim_ttl_hours(),
                },
            )
            _invalidate_active_challenges_locked(hostname=locked.hostname, ref_now=ref_now)
            released.append(locked)
    return released


@transaction.atomic
def request_custom_domain(*, store: Store, hostname: str, actor, now=None) -> StoreDomain:
    """اولین گام: ثبتِ خودِ دامنه، بدونِ هیچ تأییدی هنوز.

    اگر رزروِ تأییدنشده‌ی منقضی‌شده‌ای از فروشگاه دیگری وجود داشته باشد (بدون
    درخواستِ کمکِ فعال و بدون عملیاتِ لبه‌ی فعال)، پس از ثبت تاریخچه و حفظ پیام‌ها، ردیف عملیاتی قبلی حذف می‌شود
    و دامنه‌ی تازه همچنان در وضعیتِ ``UNVERIFIED`` ساخته می‌شود تا مالکِ جدید
    ناچار به اثباتِ مالکیت با چالشِ TXT تازه باشد.
    """
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement

    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه‌ی اختصاصی در پلنِ فعلیِ شما فعال نیست؛ برایِ استفاده پلنِ خود را ارتقا دهید.") from exc
    normalized = _normalize_or_raise(hostname)

    registry = history.lock_host(normalized)
    reclaimed_stale = False
    existing = (
        StoreDomain.objects.select_for_update(of=("self",))
        .filter(hostname=normalized, released_at__isnull=True)
        .order_by("pk")
        .first()
    )
    if existing is not None:
        if (
            existing.store_id != store.pk
            and _is_releasable_unverified_claim(existing)
            and not _claim_has_active_assist(existing)
            and not _claim_has_active_edge_operation(existing)
            and _unverified_claim_expired(existing, now=now)
        ):
            ref_now = now if now is not None else timezone.now()
            anchor = existing.created_at
            age_hours = round((ref_now - anchor).total_seconds() / 3600.0, 2) if anchor else None
            _release_unverified_reservation_locked(
                existing, registry=registry, locked=history.dependencies(existing),
                actor=actor,
                reason="stale_unverified_claim_expired",
                action_code="store.custom_domain_unverified_claim_released",
                ref_now=ref_now,
                extra_metadata={
                    "released_for_store_id": store.pk,
                    "claim_age_hours": age_hours,
                    "grace_hours": _unverified_claim_ttl_hours(),
                },
            )
            _invalidate_active_challenges_locked(hostname=normalized, ref_now=ref_now)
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

    history.current(domain, registry, actor)
    record_audit_event(
        store=store, actor=actor, action_code="store.custom_domain_requested",
        object_type="StoreDomain", object_id=domain.pk, object_label=normalized,
        metadata={"reclaimed_stale_unverified": True} if reclaimed_stale else None,
    )
    transaction.on_commit(lambda: _try_provision_email_sender(domain, actor=actor))
    return domain


@transaction.atomic
def begin_dns_verification(*, domain: StoreDomain, actor, now=None) -> StoreDomain:
    """توکنِ تأیید تازه و دارایِ مهلتِ انقضا می‌سازد و دامنه را به ``PENDING``
    می‌برد — صدورِ توکنِ تازه به‌طور خودکار توکنِ قبلی را باطل می‌کند."""
    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("فقط دامنه‌ی اختصاصی نیازِ تأییدِ DNS دارد.")
    if domain.ownership_proved:
        raise DomainVerificationError("این دامنه از قبل تأییدشده است.")
    if domain.released_at is not None or domain.retired_at is not None:
        raise DomainVerificationError("این دامنه دیگر فعال نیست و امکان شروع تأیید برای آن وجود ندارد.")

    ref_now = now if now is not None else timezone.now()
    ttl_hours = _verification_token_ttl_hours()
    expires_at = (ref_now + timedelta(hours=ttl_hours)) if ttl_hours > 0 else None

    registry = history.lock_host(domain.hostname)
    locked = StoreDomain.objects.select_for_update(of=("self",)).filter(pk=domain.pk, store_id=domain.store_id).first()
    if not locked or locked.ownership_proved or locked.released_at is not None or locked.retired_at is not None:
        raise DomainVerificationError("این دامنه دیگر فعال نیست و امکان شروع تأیید برای آن وجود ندارد.")
    period = history.current(locked, registry)
    history.event(period, "token_rotated" if locked.verification_token else "verification_requested", actor)
    locked.verification_token = secrets.token_hex(16)
    locked.verification_status = StoreDomain.VerificationStatus.PENDING
    locked.verification_requested_at = ref_now
    locked.verification_expires_at = expires_at
    locked.save(update_fields=[
        "verification_token", "verification_status", "verification_requested_at",
        "verification_expires_at", "updated_at",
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


def verify_ownership(*, domain: StoreDomain, actor, now=None) -> TxtLookup:
    """One ownership check: performs bounded DNS TXT lookup strictly OUTSIDE
    any database transaction, then enters a short atomic transaction to lock
    and re-verify that the token, hostname, store, state, and expiry are
    unchanged before marking ``PROVED``."""
    ref_now = now if now is not None else timezone.now()
    current = StoreDomain.objects.filter(pk=domain.pk).first()
    if current is None or current.released_at is not None or current.retired_at is not None:
        raise DomainVerificationError("این دامنه دیگر فعال نیست.")
    if current.verification_status != StoreDomain.VerificationStatus.PENDING or not current.verification_token:
        raise DomainVerificationError("این دامنه هنوز درخواستِ تأییدی ثبت نکرده است.")
    if _verification_token_expired(current, now=ref_now):
        raise DomainVerificationError("مهلت توکن تأیید DNS این دامنه منقضی شده است؛ لطفاً توکن تازه‌ای ایجاد کنید.")

    expected_token = current.verification_token
    expected_hostname = current.hostname
    expected_store_id = current.store_id
    expected_value = f"{VERIFICATION_VALUE_PREFIX}{expected_token}"

    # External DNS lookup strictly outside any DB transaction/row lock
    lookup = txt_lookup(expected_hostname, expected_value)
    remember_lookup(lookup)
    if not lookup.found:
        if lookup.status in (TXT_MISSING, TXT_WRONG_VALUE) and not lookup.simulated:
            from apps.notifications.services import admin_events

            admin_events.domain_verification(current, False)
        return lookup

    with transaction.atomic():
        registry = history.lock_host(expected_hostname)
        locked = StoreDomain.objects.select_for_update(of=("self",)).filter(pk=domain.pk).first()
        commit_now = now if now is not None else timezone.now()
        if not locked:
            raise DomainVerificationError("دورهٔ دامنه پایان یافته است.")
        if (
            locked.released_at is not None
            or locked.retired_at is not None
            or locked.verification_status != StoreDomain.VerificationStatus.PENDING
            or locked.verification_token != expected_token
            or locked.hostname != expected_hostname
            or locked.store_id != expected_store_id
            or _verification_token_expired(locked, now=commit_now)
        ):
            raise DomainVerificationError("وضعیت یا توکن تأیید این دامنه حین بررسی تغییر کرده یا منقضی شده است.")

        history.proof(history.current(locked, registry), actor, commit_now, lookup.simulated)
        locked.verification_status = StoreDomain.VerificationStatus.PROVED
        locked.verified_at = None
        locked.save(update_fields=["verification_status", "verified_at", "updated_at"])

        record_audit_event(
            store=locked.store, actor=actor, action_code="store.custom_domain_verified",
            object_type="StoreDomain", object_id=locked.pk, object_label=locked.hostname,
            metadata={"simulated": True} if lookup.simulated else None,
        )
        from apps.notifications.services import admin_events

        admin_events.domain_verification(locked, True)
        transaction.on_commit(lambda: _try_provision_email_sender(locked, actor=actor))
    return lookup


def check_dns_verification(*, domain: StoreDomain, actor) -> bool:
    """تأییدِ DNS؛ فقط در صورتِ یافتنِ رکوردِ TXT درست، ``PROVED`` میشود و True برمیگرداند. (جزئیاتِ نتیجه: ``verify_ownership``)"""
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
    expected_aaaa_targets: tuple[str, ...] = ()
    observed_aaaa_targets: tuple[str, ...] = ()


@dataclass(frozen=True)
class DomainReadinessCheck:
    """Combined persisted DNS-routing + TLS + optional storefront-identity readiness result."""

    routing: DnsRoutingCheck
    tls: SslConnectionCheck | None
    identity: object | None = None

    @property
    def ready(self) -> bool:
        return bool(
            self.routing.connected
            and self.tls
            and self.tls.reachable
            and (self.identity is None or getattr(self.identity, "ok", False))
        )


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


def _canon_ips(values) -> tuple[str, ...]:
    import ipaddress

    out = []
    for raw in values or ():
        s = str(raw or "").strip()
        if not s:
            continue
        try:
            out.append(str(ipaddress.ip_address(s)))
        except ValueError:
            out.append(s.lower())
    return tuple(sorted(set(out)))


def check_dns_routing(hostname: str) -> DnsRoutingCheck:
    """Check A/AAAA/CNAME against the deployment's declared RastiSi targets using strict RRset rules
    (matching dns_diagnostics: reject mixed valid+invalid IPs, support IPv6-only targets, reject unexpected AAAA).
    In the simulated preview NO lookup is made (``dns_simulation``)."""
    instructions = custom_domain_connection_instructions(hostname)
    expected_a = _canon_ips(instructions["a_targets"])
    expected_aaaa = _canon_ips(instructions["aaaa_targets"])
    expected_cname = (instructions["cname_target"] or "").strip().lower().rstrip(".")
    if dns_verification_mode.is_simulated() and instructions["configured"]:
        connected = dns_simulation.routing_connected()
        return DnsRoutingCheck(
            configured=True, connected=connected,
            expected_a_targets=expected_a,
            observed_a_targets=expected_a[:1] if connected and expected_a else (),
            expected_cname=expected_cname,
            observed_cname=expected_cname if connected and not expected_a and not expected_aaaa else "",
            error="",
            expected_aaaa_targets=expected_aaaa,
            observed_aaaa_targets=expected_aaaa[:1] if connected and expected_aaaa and not expected_a else (),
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
            expected_aaaa_targets=expected_aaaa,
            observed_aaaa_targets=(),
        )

    observed_a: tuple[str, ...] = ()
    observed_aaaa: tuple[str, ...] = ()
    observed_cname = ""
    errors = []

    # Always inspect A, AAAA, and CNAME regardless of which target types are expected (R05 strict RRset validation).
    # NoAnswer/NXDOMAIN mean the RRset is absent (not a resolver outage); timeouts/SERVFAIL/errors stay in ``errors``.
    try:
        observed_a = _canon_ips(_resolve_record_strings(hostname, "A"))
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        observed_a = ()
    except (dns.exception.DNSException, OSError) as exc:
        errors.append(f"A: {exc}")

    try:
        observed_aaaa = _canon_ips(_resolve_record_strings(hostname, "AAAA"))
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        observed_aaaa = ()
    except (dns.exception.DNSException, OSError) as exc:
        errors.append(f"AAAA: {exc}")

    try:
        cname_values = _resolve_record_strings(hostname, "CNAME")
        observed_cname = cname_values[0].lower().rstrip(".") if cname_values else ""
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
        observed_cname = ""
    except (dns.exception.DNSException, OSError) as exc:
        errors.append(f"CNAME: {exc}")

    expected_a_set = set(expected_a)
    expected_aaaa_set = set(expected_aaaa)
    obs_a_set = set(observed_a)
    obs_aaaa_set = set(observed_aaaa)

    cname_present = bool(observed_cname)
    cname_ok = bool(expected_cname and observed_cname == expected_cname)
    cname_conflict_with_addr = bool(cname_present and (obs_a_set or obs_aaaa_set) and not cname_ok)
    unexpected_cname = bool(cname_present and not cname_ok)
    a_ok = bool(obs_a_set) and bool(expected_a_set) and obs_a_set.issubset(expected_a_set)
    aaaa_ok = bool(obs_aaaa_set) and bool(expected_aaaa_set) and obs_aaaa_set.issubset(expected_aaaa_set)
    bad_a = bool(obs_a_set) and (not expected_a_set or not obs_a_set.issubset(expected_a_set))
    bad_aaaa = bool(obs_aaaa_set) and (not expected_aaaa_set or not obs_aaaa_set.issubset(expected_aaaa_set))

    connected = bool(
        (cname_ok or a_ok or aaaa_ok)
        and not bad_a
        and not bad_aaaa
        and not unexpected_cname
        and not cname_conflict_with_addr
        and not errors
    )
    if cname_conflict_with_addr and not errors:
        errors.append("CNAME conflicts with address records")
    elif unexpected_cname and not errors:
        errors.append("unexpected CNAME record")
    if bad_a and not errors:
        errors.append("A record includes non-platform address")
    if bad_aaaa and not errors:
        errors.append("AAAA record includes non-platform address")
    return DnsRoutingCheck(
        configured=True,
        connected=connected,
        expected_a_targets=expected_a,
        observed_a_targets=observed_a,
        expected_cname=expected_cname,
        observed_cname=observed_cname,
        error="; ".join(errors),
        expected_aaaa_targets=expected_aaaa,
        observed_aaaa_targets=observed_aaaa,
    )


def check_storefront_identity(domain: StoreDomain):
    """Run signed, nonce-bound storefront identity verification (D-08). Simulated mode mirrors TLS readiness."""
    from apps.stores.services import domain_identity_service as identity_svc

    if dns_verification_mode.is_simulated():
        ready = dns_simulation.tls_ready()
        return identity_svc.IdentityResult(ready, identity_svc.OK if ready else identity_svc.UNREACHABLE)
    return identity_svc.verify_storefront_identity(domain)


def _certificate_matches(infra, fingerprint):
    import re
    expected = infra.certificate_fingerprint_sha256 if infra else ""
    return bool(isinstance(fingerprint, str) and re.fullmatch("[a-fA-F0-9]{64}", fingerprint)
                and (not expected or expected.lower() == fingerprint.lower()))


def require_domain_entitlement(store):
    from apps.subscriptions.feature_catalog import DOMAINS_CUSTOM
    from apps.subscriptions.services import enforcement
    try:
        enforcement.enforce_feature(store, DOMAINS_CUSTOM)
    except enforcement.FeatureNotAvailable as exc:
        raise DomainVerificationError("دامنه اختصاصی در پلن فعلی فعال نیست.") from exc


def refresh_custom_domain_readiness(*, domain: StoreDomain, actor, verify_identity: bool | None = None) -> DomainReadinessCheck:
    """Run real routing/TLS (and store-bound identity when enabled) checks and persist their operational state."""
    from apps.stores.models import DomainInfrastructure

    if domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("بررسی اتصال فقط برای دامنه‌ی اختصاصی انجام می‌شود.")
    if not domain.ownership_proved:
        raise DomainVerificationError("ابتدا مالکیت دامنه را با رکورد TXT تأیید کنید.")

    pre_infra = DomainInfrastructure.objects.filter(domain=domain).first()
    snap_store_id = domain.store_id
    snap_hostname = domain.hostname
    snap_generation = int(pre_infra.edge_generation) if pre_infra is not None else -1

    started_at = timezone.now()
    routing = check_dns_routing(snap_hostname)
    tls_result = check_ssl_connection(snap_hostname) if routing.connected else None
    real = not dns_verification_mode.is_simulated()
    require_identity = real or bool(verify_identity or getattr(settings, "RASTISI_REQUIRE_STOREFRONT_IDENTITY_ON_ACTIVATION", False))
    if real and tls_result and tls_result.reachable and (
        not _certificate_matches(pre_infra, tls_result.fingerprint_sha256)
        or not tls_result.certificate_expires_at or tls_result.certificate_expires_at <= timezone.now()
    ):
        tls_result = SslConnectionCheck(False, tls_result.certificate_expires_at, "Invalid certificate evidence")
    identity_result = (
        check_storefront_identity(domain)
        if (require_identity and routing.connected and tls_result and tls_result.reachable)
        else None
    )
    checked_at = timezone.now()

    with transaction.atomic():
        history.lock_host(domain.hostname)
        locked = StoreDomain.objects.select_for_update(of=("self",)).get(pk=domain.pk)
        infra_lock = DomainInfrastructure.objects.select_for_update().filter(domain=locked).first()
        cur_generation = int(infra_lock.edge_generation) if infra_lock is not None else -1
        if (
            (locked.tls_checked_at is not None and locked.tls_checked_at > started_at)
            or (real and tls_result and tls_result.reachable and not _certificate_matches(infra_lock, tls_result.fingerprint_sha256))
            or locked.store_id != snap_store_id
            or locked.hostname != snap_hostname
            or locked.retired_at is not None
            or locked.released_at is not None
            or cur_generation != snap_generation
        ):
            raise DomainVerificationError("وضعیت دامنه یا نسل زیرساخت حین بررسی تغییر کرده است؛ لطفاً دوباره بررسی کنید.")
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
            tls_ok = bool(tls_result.reachable and (identity_result is None or identity_result.ok))
            locked.tls_status = (
                StoreDomain.TlsStatus.READY
                if tls_ok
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

        if identity_result is not None:
            infra, _ = DomainInfrastructure.objects.select_for_update().get_or_create(domain=locked)
            summary = dict(infra.dns_last_summary or {})
            summary["identity_check"] = {
                "ok": bool(identity_result.ok),
                "code": str(identity_result.code),
                "checked_at": checked_at.isoformat(),
                "store_id": locked.store_id,
                "hostname": locked.hostname,
                "edge_generation": int(infra.edge_generation),
                "cert_fingerprint": str(tls_result.fingerprint_sha256 if tls_result else ""),
            }
            infra.dns_last_summary = summary
            infra.save(update_fields=["dns_last_summary", "updated_at"])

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
            **({"identity_ok": bool(identity_result.ok), "identity_code": identity_result.code} if identity_result is not None else {}),
        },
    )
    return DomainReadinessCheck(routing=routing, tls=tls_result, identity=identity_result)


def custom_domain_is_ready_for_activation(domain: StoreDomain) -> bool:
    """Require a recent successful routing + TLS check, non-expired cert, healthy non-suspended edge state,
    no ambiguous provider writes, and (when recorded or configured) fresh store-bound storefront identity matching edge generation."""
    from apps.stores.models import DomainAssistRequest, DomainInfrastructure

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
    if (
        not 0 <= (now - domain.routing_checked_at).total_seconds() <= max_age
        or not 0 <= (now - domain.tls_checked_at).total_seconds() <= max_age
    ):
        return False

    if domain.tls_certificate_expires_at is None:
        if not dns_verification_mode.is_simulated():
            return False
    elif domain.tls_certificate_expires_at <= now:
        return False

    # Never allow activation while ANY assist request (active, cancelled, expired, or completed) has an unresolved write
    from apps.stores.services import domain_assist_service

    if domain_assist_service.has_unresolved_writes_for_domain(domain):
        return False

    infra = DomainInfrastructure.objects.filter(domain=domain).first()
    if infra is not None:
        if infra.suspended_at is not None:
            return False
        if infra.state in (
            DomainInfrastructure.State.FAILED,
            DomainInfrastructure.State.REMOVING,
            DomainInfrastructure.State.REMOVED,
        ):
            return False
        if infra.health_state in ("down", "degraded") or (infra.dns_last_summary or {}).get("pending_edge_cleanup"):
            return False
        if infra.certificate_not_after is not None and infra.certificate_not_after <= now:
            return False

        id_ev = (infra.dns_last_summary or {}).get("identity_check")
        if isinstance(id_ev, dict):
            if id_ev.get("ok") is not True:
                return False
            if id_ev.get("store_id") != domain.store_id or id_ev.get("hostname") != domain.hostname:
                return False
            if type(id_ev.get("edge_generation")) is not int or id_ev["edge_generation"] != infra.edge_generation:
                return False
            if not dns_verification_mode.is_simulated() and not _certificate_matches(infra, id_ev.get("cert_fingerprint")):
                return False
            try:
                checked_dt = datetime.fromisoformat(str(id_ev.get("checked_at", "")))
                if timezone.is_naive(checked_dt) or not 0 <= (now - checked_dt).total_seconds() <= max_age:
                    return False
            except ValueError:
                return False
        elif not dns_verification_mode.is_simulated():
            return False
    elif not dns_verification_mode.is_simulated():
        return False

    return True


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
    members = StoreMembership.objects
    if transaction.get_connection().in_atomic_block:
        members = members.select_for_update()
    if pk is None or not members.filter(
        store=store, user_id=pk, role=StoreMembership.Role.OWNER, status=StoreMembership.MembershipStatus.ACTIVE,
    ).exists():
        raise DomainVerificationError("فقط مالکِ فعلیِ فروشگاه می‌تواند دامنهٔ اختصاصی را فعال کند.")


def revoke_outstanding_approvals(*, store=None) -> int:
    """Used only under a transfer lock or the offline rollback maintenance gate."""
    from apps.stores.models import DomainActivationGrant

    grants = DomainActivationGrant.objects.filter(consumed_at=None, revoked_at=None)
    if store is not None:
        grants = grants.filter(store=store)
    return grants.update(revoked_at=timezone.now())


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
        registry = history.lock_host(domain.hostname)
        domain = StoreDomain.objects.select_for_update(of=("self",)).filter(pk=domain.pk, store=store, hostname=registry.hostname).first()
        if not domain or domain.retired_at:
            raise DomainVerificationError("دامنه دیگر فعال نیست.")
        _require_current_owner(actor, store)
        period = history.current(domain, registry)
        revoke_activation_grants(domain)
        history.event(period, "activation_approved", actor)
        return DomainActivationGrant.objects.create(
            period=period,
            store=store, domain=domain, hostname=domain.hostname, actor=actor, reference=GRANT_REFERENCE_OTP,
            expires_at=timezone.now() + ACTIVATION_GRANT_TTL,
        )



def _is_safe_platform_fallback_hostname(domain: StoreDomain) -> bool:
    """Verify a candidate platform fallback hostname belongs to RastiSi's namespace,
    is not a reserved platform label, and does not collide with another store's admin_subdomain."""
    from apps.stores.hostnames import RESERVED_PLATFORM_SUBDOMAINS, rastisi_owned_domain_suffixes

    host = (domain.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    matched_label = None
    for suffix in rastisi_owned_domain_suffixes():
        dot_suffix = f".{suffix.lower()}"
        if host.endswith(dot_suffix):
            label = host[: -len(dot_suffix)]
            if label and "." not in label:
                matched_label = label
                break
    if not matched_label:
        return False
    if matched_label in RESERVED_PLATFORM_SUBDOMAINS:
        return False
    if Store.objects.filter(admin_subdomain=matched_label).exclude(pk=domain.store_id).exists():
        return False
    return True


def eligible_platform_fallback(
    store: Store,
    *,
    exclude_pk: int | None = None,
    for_update: bool = False,
    prefer_permanent_only: bool = False,
) -> StoreDomain | None:
    """Return the highest-priority safe, live, same-store RastiSi platform fallback address.

    Priority:
    1. Verified, non-retired, non-released, non-suspended ``PLATFORM_SUBDOMAIN`` (permanent handle)
    2. Verified, non-retired, non-released, non-suspended ``GENERATED_TRIAL`` (when ``prefer_permanent_only`` is False)
    """
    from django.db.models import Case, IntegerField, Q, Value, When

    allowed_types = (
        (StoreDomain.DomainType.PLATFORM_SUBDOMAIN,)
        if prefer_permanent_only
        else (StoreDomain.DomainType.PLATFORM_SUBDOMAIN, StoreDomain.DomainType.GENERATED_TRIAL)
    )
    qs = StoreDomain.objects
    if for_update:
        qs = qs.select_for_update(of=("self",))
    qs = (
        qs.filter(
            store_id=store.pk,
            domain_type__in=allowed_types,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            retired_at__isnull=True,
            released_at__isnull=True,
        )
        .filter(Q(infrastructure__isnull=True) | Q(infrastructure__suspended_at__isnull=True))
    )
    if exclude_pk is not None:
        qs = qs.exclude(pk=exclude_pk)
    qs = qs.annotate(
        _fallback_rank=Case(
            When(domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
    ).order_by("_fallback_rank", "hostname")
    for candidate in qs:
        if _is_safe_platform_fallback_hostname(candidate):
            return candidate
    return None


_TERMINAL_OWNERSHIP_STATES = ("retired", "released", "expired", "revoked", "transferred")
_INTENTIONAL_RETIRE_AUDIT_CODES = ("store.handle_claimed", "store.handle_renamed_by_superuser")


def _has_terminal_or_foreign_period(hostname: str, store_id: int) -> bool:
    """True if ``hostname`` has ANY cross-tenant, ended, or terminal ownership period
    (including ``retired``, which is terminal and immutable under Architecture A)."""
    from django.db.models import Q
    from apps.stores.models import DomainOwnershipPeriod

    return DomainOwnershipPeriod.objects.filter(hostname=hostname).filter(
        ~Q(store_id=store_id) | Q(state__in=_TERMINAL_OWNERSHIP_STATES) | Q(ended_at__isnull=False)
    ).exists()


def _find_accidental_fallback_retirement(store: Store, *, for_update: bool = False) -> tuple[StoreDomain | None, str]:
    """Distinguish accidental fallback retirement (caused by legacy custom-domain activation
    or migration backfill) from intentional retirement using authoritative evidence.

    Returns ``(retired_domain, evidence_kind)`` or ``(None, "")`` if no authoritative
    evidence proves accidental fallback loss.
    """
    from django.db.models import Q
    from apps.core.models import AuditLogEntry
    from apps.stores.models import DomainOwnershipPeriod
    from apps.stores.resolution import domain_is_suspended

    active_custom_primary = (
        StoreDomain.objects.filter(
            store_id=store.pk,
            domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN,
            is_primary=True,
            verification_status=StoreDomain.VerificationStatus.VERIFIED,
            retired_at__isnull=True,
            released_at__isnull=True,
        )
        .filter(Q(infrastructure__isnull=True) | Q(infrastructure__suspended_at__isnull=True))
        .first()
    )
    if active_custom_primary is None:
        return None, ""

    qs = StoreDomain.objects.filter(
        store_id=store.pk,
        domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
        verification_status=StoreDomain.VerificationStatus.VERIFIED,
        retired_at__isnull=False,
        released_at__isnull=True,
        is_primary=False,
    ).filter(Q(infrastructure__isnull=True) | Q(infrastructure__suspended_at__isnull=True))
    if for_update:
        qs = qs.select_for_update(of=("self",))

    import json

    def _extract_summary_field(summary_text: str, key: str) -> str:
        if not summary_text:
            return ""
        try:
            data = json.loads(summary_text)
            if isinstance(data, dict):
                val = data.get(key)
                return str(val).strip().lower() if val else ""
        except (TypeError, ValueError):
            pass
        return ""

    # Intentional retirement audit hostnames (handle claim or superuser rename) must never be treated as accidental.
    intentional_hosts = set()
    for entry in AuditLogEntry.objects.filter(
        store_id=store.pk, action_code__in=_INTENTIONAL_RETIRE_AUDIT_CODES,
    ).only("before_summary"):
        old_h = _extract_summary_field(entry.before_summary, "old_hostname")
        if old_h:
            intentional_hosts.add(old_h)

    activated_old_primaries = set()
    for entry in AuditLogEntry.objects.filter(
        store_id=store.pk, action_code="store.custom_domain_activated",
    ).only("before_summary"):
        old_p = _extract_summary_field(entry.before_summary, "old_primary")
        if old_p:
            activated_old_primaries.add(old_p)

    has_any_platform_handle = StoreDomain.objects.filter(
        store_id=store.pk, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
    ).exists()

    for cand in qs.order_by("-retired_at", "hostname"):
        if not _is_safe_platform_fallback_hostname(cand):
            continue
        if domain_is_suspended(cand):
            continue
        if DomainOwnershipPeriod.objects.filter(hostname=cand.hostname).exclude(store_id=store.pk).exists():
            continue
        if cand.hostname.lower() in intentional_hosts:
            continue
        if cand.hostname.lower() in activated_old_primaries:
            return cand, "activation_audit"
        # Migration-backfilled / legacy activation without an explicit audit row: only qualify when
        # the store has never claimed a permanent handle and the retired trial belongs solely to this store
        # with no released/revoked/transferred/expired period.
        non_retired_bad = DomainOwnershipPeriod.objects.filter(hostname=cand.hostname).filter(
            ~Q(store_id=store.pk) | Q(state__in=("released", "expired", "revoked", "transferred")) | Q(ended_at__isnull=False)
        ).exists()
        if not has_any_platform_handle and not non_retired_bad:
            return cand, "legacy_backfill"

    return None, ""


class _FallbackAllocationCollision(Exception):
    """Internal retry signal when a candidate recovery hostname collides under lock."""


def _provision_fresh_platform_fallback(*, store: Store, actor, now) -> StoreDomain:
    """Allocate a brand-new, globally unique, verified non-primary ``GENERATED_TRIAL``
    fallback hostname with its own ``DomainRegistry`` and ``proved`` ``DomainOwnershipPeriod``.
    Never reuses a retired hostname, never modifies ``store.platform_code``, and never
    alters any terminal ownership period."""
    from django.conf import settings as django_settings
    from django.db import IntegrityError
    from apps.stores.services.domain_namespace_service import platform_owned_hosts_for_label
    from apps.stores.services.platform_code_service import (
        generate_unique_platform_code,
        is_platform_code_available,
    )

    suffix = django_settings.RASTISI_ADMIN_DOMAIN_SUFFIX.lower()
    for _ in range(20):
        code = generate_unique_platform_code().lower()
        hostname = f"{code}.{suffix}"
        hosts = platform_owned_hosts_for_label(code)
        try:
            with transaction.atomic():
                regs = history.lock_hosts(hosts)
                reg = next((r for r in regs if r.hostname == hostname), None)
                if reg is None or not is_platform_code_available(
                    code, exclude_store_id=store.pk, ignore_registry_without_history=True
                ):
                    raise _FallbackAllocationCollision(code)
                new_domain = StoreDomain.objects.create(
                    store=store,
                    hostname=hostname,
                    is_primary=False,
                    domain_type=StoreDomain.DomainType.GENERATED_TRIAL,
                    verification_status=StoreDomain.VerificationStatus.VERIFIED,
                    verified_at=now,
                )
                history.current(new_domain, reg, actor=actor)
                return new_domain
        except (IntegrityError, _FallbackAllocationCollision):
            continue
    raise DomainVerificationError("امکان ایجاد نشانی جایگزینِ یکتای جدید برای فروشگاه فراهم نشد.")


def inspect_platform_fallback_recovery(store: Store) -> dict:
    """Read-only inspection for dry-run audits: determines whether an active store qualifies
    for fallback continuity recovery and which safe recovery mode would be used."""
    if store.status != Store.Status.ACTIVE:
        return {"status": "inactive", "affected": False, "mode": ""}
    existing = eligible_platform_fallback(store)
    if existing is not None:
        return {"status": "already_healthy", "affected": False, "mode": "already_healthy", "hostname": existing.hostname}
    retired_cand, evidence = _find_accidental_fallback_retirement(store, for_update=False)
    if retired_cand is None:
        return {"status": "not_qualifying", "affected": False, "mode": ""}
    if _has_terminal_or_foreign_period(retired_cand.hostname, store.pk):
        return {
            "status": "affected",
            "affected": True,
            "mode": "provision_fresh_fallback",
            "evidence": evidence,
            "previous_retired_hostname": retired_cand.hostname,
        }
    return {
        "status": "affected",
        "affected": True,
        "mode": "unretire_non_terminal_fallback",
        "evidence": evidence,
        "previous_retired_hostname": retired_cand.hostname,
    }


@transaction.atomic
def recover_retired_platform_fallback(*, store: Store, actor, reason: str = "") -> dict:
    """Safely, idempotently, and with audit logging establish a legitimate same-store
    RastiSi platform fallback for an ACTIVE store affected by accidental fallback retirement.

    Architecture A guarantees:
    - Never revives any ``StoreDomain`` whose ``DomainOwnershipPeriod`` is in a terminal
      state (including ``retired``, ``released``, ``expired``, ``revoked``, ``transferred``)
      or belongs to another store, keeping the routing projection consistent with
      append-only ownership history.
    - Distinguishes accidental fallback retirement from intentional retirement using
      authoritative audit/lifecycle evidence.
    - When the old retired hostname has a terminal ownership period and cannot legitimately
      be revived, provisions a fresh, globally unique same-store ``GENERATED_TRIAL`` fallback.
    - Never alters ``is_primary``, existing storefront service, or terminal ownership records.
    """
    history.lock_hosts(StoreDomain.objects.filter(store_id=store.pk).values_list("hostname", flat=True))
    list(StoreDomain.objects.select_for_update(of=("self",)).filter(store_id=store.pk).order_by("pk"))
    locked_store = Store.objects.select_for_update(no_key=True).get(pk=store.pk)
    if locked_store.status != Store.Status.ACTIVE:
        raise DomainVerificationError("بازیابی نشانی جایگزین فقط برای فروشگاه فعال مجاز است.")

    existing = eligible_platform_fallback(locked_store, for_update=True)
    if existing is not None:
        return {
            "recovered": False,
            "already_healthy": True,
            "mode": "already_healthy",
            "domain": existing,
            "hostname": existing.hostname,
        }

    retired_cand, evidence = _find_accidental_fallback_retirement(locked_store, for_update=True)
    if retired_cand is None:
        raise DomainVerificationError(
            "شواهدِ معتبرِ بازنشستگیِ ناخواسته‌ی نشانی جایگزین برای این فروشگاه یافت نشد."
        )

    now = timezone.now()
    if _has_terminal_or_foreign_period(retired_cand.hostname, locked_store.pk):
        # Old hostname has a terminal/immutable ownership period (e.g. state='retired' from
        # legacy activation or migration 0031 backfill). Never revive it; allocate a fresh safe fallback.
        recovered_domain = _provision_fresh_platform_fallback(store=locked_store, actor=actor, now=now)
        mode = "provision_fresh_fallback"
        before_data = {"previous_retired_hostname": retired_cand.hostname, "previous_period_terminal": True}
    else:
        old_retired_at = retired_cand.retired_at.isoformat() if retired_cand.retired_at else None
        retired_cand.retired_at = None
        retired_cand.save(update_fields=["retired_at", "updated_at"])
        recovered_domain = retired_cand
        mode = "unretire_non_terminal_fallback"
        before_data = {"retired_at": old_retired_at, "is_primary": False, "previous_retired_hostname": retired_cand.hostname}

    record_audit_event(
        store=locked_store,
        actor=actor,
        action_code="store.platform_fallback_recovered",
        object_type="StoreDomain",
        object_id=recovered_domain.pk,
        object_label=recovered_domain.hostname,
        before=before_data,
        after={"retired_at": None, "is_primary": False, "hostname": recovered_domain.hostname, "mode": mode},
        metadata={
            "reason": (reason or "fallback_continuity_recovery")[:200],
            "domain_type": recovered_domain.domain_type,
            "mode": mode,
            "evidence": evidence,
            "previous_retired_hostname": retired_cand.hostname,
        },
    )
    return {
        "recovered": True,
        "already_healthy": False,
        "mode": mode,
        "evidence": evidence,
        "previous_retired_hostname": retired_cand.hostname,
        "domain": recovered_domain,
        "hostname": recovered_domain.hostname,
    }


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

    history.lock_hosts(StoreDomain.objects.filter(store=store).values_list("hostname", flat=True))
    locked_domain = StoreDomain.objects.select_for_update(of=("self",)).filter(pk=domain.pk, store=store).first()
    if not locked_domain:
        raise DomainVerificationError("دامنه دیگر متعلق به این فروشگاه نیست.")
    locked_store = Store.objects.select_for_update(no_key=True).get(pk=store.pk)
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
    if locked_grant.period_id and locked_grant.period.current_domain_id != locked_domain.pk:
        raise DomainVerificationError("دورهٔ مجوز پایان یافته است.")
    if locked_grant.reference != GRANT_REFERENCE_OTP:
        raise DomainVerificationError("تأییدِ نهایی برای این دامنه معتبر نیست؛ دوباره با کدِ پیامکی تأیید کنید.")
    _require_current_owner(actor, locked_store)      # re-validated at consumption, under the locks: a membership revoked meanwhile cannot activate
    if locked_domain.domain_type != StoreDomain.DomainType.CUSTOM_DOMAIN:
        raise DomainVerificationError("فقط دامنه‌ی اختصاصیِ تأییدشده قابلِ فعال‌سازی است.")
    if locked_domain.retired_at is not None:
        raise DomainVerificationError("این دامنه بازنشسته شده و قابلِ فعال‌سازی نیست.")
    if not locked_domain.ownership_proved:
        raise DomainVerificationError("این دامنه هنوز تأیید نشده؛ ابتدا تأییدِ DNS را کامل کنید.")
    if domain_is_suspended(locked_domain):
        raise DomainVerificationError("این دامنه تعلیق یا قطع شده است و قابلِ فعال‌سازی نیست.")
    if locked_store.status in (Store.Status.SUSPENDED, Store.Status.CLOSED):
        raise DomainVerificationError("فروشگاه فعال نیست؛ فعال‌سازیِ دامنه ممکن نیست.")
    require_domain_entitlement(locked_store)
    if not custom_domain_is_ready_for_activation(locked_domain):
        raise DomainVerificationError(
            "دامنه هنوز آماده‌ی فعال‌سازی نیست؛ ابتدا «بررسی اتصال و SSL» را با موفقیت کامل کنید."
        )

    # Fallback continuity invariant: validate that a safe same-store RastiSi platform fallback
    # exists BEFORE consuming the activation grant or mutating the current primary.
    old_primary = StoreDomain.objects.select_for_update(of=("self",)).filter(store=locked_store, is_primary=True).first()
    fallback_after = eligible_platform_fallback(locked_store, exclude_pk=locked_domain.pk, for_update=True)
    if fallback_after is None:
        raise DomainVerificationError(
            "پیش از فعال‌سازیِ دامنه‌ی اختصاصی، وجودِ یک نشانیِ جایگزینِ امنِ راستیسی برای فروشگاه الزامی است؛ "
            "دامنه‌ی فعلی بدون تغییر باقی ماند."
        )

    locked_grant.consumed_at = now
    locked_grant.save(update_fields=["consumed_at", "updated_at"])

    if old_primary is not None and old_primary.pk != locked_domain.pk:
        old_primary.is_primary = False
        update_fields = ["is_primary", "updated_at"]
        if old_primary.domain_type == StoreDomain.DomainType.PLATFORM_SUBDOMAIN:
            old_primary.retired_at = None
        elif old_primary.domain_type == StoreDomain.DomainType.GENERATED_TRIAL:
            # Preserve the generated trial address whenever no eligible permanent platform handle exists;
            # retire it only when a verified permanent PLATFORM_SUBDOMAIN fallback is already live.
            permanent_fallback = eligible_platform_fallback(
                locked_store, exclude_pk=old_primary.pk, for_update=True, prefer_permanent_only=True,
            )
            if permanent_fallback is not None:
                old_primary.retired_at = now
                update_fields.append("retired_at")
            else:
                old_primary.retired_at = None
        else:
            old_primary.retired_at = now
            update_fields.append("retired_at")
        old_primary.save(update_fields=update_fields)
        if old_primary.retired_at:
            history.record(old_primary, "retired", actor)

    locked_domain.is_primary = True
    if locked_domain.verification_status == StoreDomain.VerificationStatus.PROVED:
        locked_domain.verified_at = locked_domain.ownership_period.verified_at
        locked_domain.verification_status = StoreDomain.VerificationStatus.VERIFIED
    locked_domain.save(update_fields=["is_primary", "verification_status", "verified_at", "updated_at"])
    history.record(locked_domain, "activated", actor)

    record_audit_event(
        store=locked_store, actor=actor, action_code="store.custom_domain_activated",
        object_type="StoreDomain", object_id=locked_domain.pk, object_label=locked_domain.hostname,
        before={"old_primary": old_primary.hostname if old_primary else None},
        after={"hostname": locked_domain.hostname, "grant": str(locked_grant.grant_id), "authorization": locked_grant.reference},
    )
    transaction.on_commit(lambda: _try_provision_email_sender(locked_domain, actor=actor))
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
        from apps.stores.models import DomainInfrastructure

        from apps.stores.services import domain_assist_service

        infra = DomainInfrastructure.objects.filter(domain=domain).first()
        now_adv = timezone.now()
        cert_ok = (domain.tls_certificate_expires_at is None or domain.tls_certificate_expires_at > now_adv)
        if (
            domain.retired_at is None
            and domain.routing_status == StoreDomain.RoutingStatus.CONNECTED
            and domain.tls_status == StoreDomain.TlsStatus.READY
            and cert_ok
            and not domain_assist_service.has_unresolved_writes_for_domain(domain)
            and (
                infra is None
                or (
                    infra.suspended_at is None
                    and infra.health_state not in ("down", "degraded")
                    and infra.state not in (
                        DomainInfrastructure.State.FAILED,
                        DomainInfrastructure.State.REMOVING,
                        DomainInfrastructure.State.REMOVED,
                    )
                )
            )
        ):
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
    elif not (result.tls and result.tls.reachable) or (result.identity is not None and not result.identity.ok):
        outcome = "tls_pending"
    else:
        outcome = "ready"
    return DomainAdvanceResult(outcome=outcome, ownership_just_verified=just_verified, routing=result.routing, tls=result.tls,
                               simulated=dns_verification_mode.is_simulated())
