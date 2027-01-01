import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from .hostnames import normalize_admin_subdomain, normalize_hostname


class StoresTimestampedModel(models.Model):
    """Local created_at/updated_at base for the ``stores`` app.

    ``apps.core.models.TimeStampedModel`` is not reused here on purpose.
    Several existing apps (catalog, orders, customers, ...) import from
    ``apps.core``, and a later foundation PR (see
    ``docs/architecture/SAAS_MIGRATION_PLAN.md``, PR 4) is expected to add a
    ``store`` foreign key to ``apps.core.ShopSettings`` itself — i.e. `core`
    is expected to depend on `stores` in the future. If `stores` imported
    from `core` now, that would set up a circular dependency between the two
    apps as soon as PR 4 lands. Defining timestamps locally here keeps
    `stores` dependency-free of `core` and avoids that future cycle.
    """

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Store(StoresTimestampedModel):
    """A Store is the authoritative SaaS tenant and data-ownership boundary.

    Every future commerce record must be either platform-global by explicit
    design, or owned directly or indirectly by exactly one Store. ``Store``
    is a new, independent domain entity — it is not ``apps.catalog.Vendor``
    and does not replace it. See ``docs/architecture/SAAS_DOMAIN_DECISIONS.md``
    (ADR-1) for why the two are kept separate.

    This model intentionally has no owner field — Store ownership is
    represented exclusively through an active ``StoreMembership`` with
    ``role=OWNER`` (ADR-2). It also has no billing/subscription/theme/payment
    fields, and no *public storefront* domain fields (``StoreDomain`` is a
    separate model on purpose, with its own merchant-driven verification
    lifecycle).

    ``admin_subdomain`` (Phase 1B / ADR-16, see
    ``docs/architecture/SAAS_DOMAIN_DECISIONS.md``) is the one domain-shaped
    field that *does* live directly on ``Store``, precisely because it is
    the opposite of ``StoreDomain`` in every way that matters: platform-
    assigned (not merchant-supplied), never subject to DNS/HTTP
    verification, and deliberately independent from whatever public
    storefront domain(s) the Store has today — changing or losing every
    ``StoreDomain`` row must never change the merchant admin host.
    """

    class Status(models.TextChoices):
        PROVISIONING = "provisioning", "در حال آماده‌سازی"
        ACTIVE = "active", "فعال"
        SUSPENDED = "suspended", "معلق"
        CLOSED = "closed", "بسته‌شده"

    public_id = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        unique=True,
        help_text="شناسه‌ی عمومی پایدار برای ارجاع خارجی (API، صورتحساب، پشتیبانی).",
    )
    name = models.CharField("نام فروشگاه", max_length=200)
    slug = models.SlugField(
        "اسلاگ",
        max_length=200,
        unique=True,
        allow_unicode=True,
        help_text="یکتای سراسری در کل پلتفرم — نه فقط در یک فروشگاه.",
    )
    admin_subdomain = models.CharField(
        "زیردامنه‌ی مدیریت",
        max_length=63,
        unique=True,
        help_text=(
            "بخش پایدار زیردامنه‌ی پنل مدیریت، مستقل از دامنه‌ی عمومی فروشگاه "
            "(مثل «digilool» در https://digilool.rastisi.ir/admin-portal/). "
            "برخلاف slug، همیشه ASCII و DNS-safe است — چون این مقدار مستقیماً "
            "بخشی از یک Host واقعی می‌شود، نه فقط یک URL path."
        ),
    )
    status = models.CharField(
        "وضعیت",
        max_length=20,
        choices=Status.choices,
        default=Status.PROVISIONING,
        db_index=True,
    )
    platform_code = models.CharField(
        "کد پایدار پلتفرم",
        max_length=9,
        unique=True,
        editable=False,
        help_text=(
            "شناسه‌ی ۹ نویسه‌ای پایدار و قابل‌تایپ (ADR-94) — پایه‌ی نام "
            "میزبان آزمایشی «{code}.rastisi.ir». برخلاف public_id (UUID، "
            "برای ارجاع فنی) یا admin_subdomain (میزبان پنل مدیریت)، هرگز "
            "تغییر نمی‌کند و هرگز به فروشگاه دیگری واگذار نمی‌شود، حتی پس از "
            "تغییر زیردامنه‌ی عمومی."
        ),
    )
    onboarding_completed_at = models.DateTimeField(
        "زمان تکمیل راه‌اندازی",
        null=True, blank=True,
        help_text=(
            "تا این مقدار خالی است، فروشگاه خصوصی است (Section 6) — فقط "
            "برایِ مالک/کارکنانِ عضو با پیش‌نمایشِ احرازهویت‌شده قابل‌دیدن، نه "
            "برایِ بازدیدکنندهٔ ناشناس، حتی اگر Store.status=active باشد. "
            "``apps.stores.services.publication_service`` تنها جایِ مجاز "
            "برایِ خواندنِ این مقدار در تصمیمِ «آیا این فروشگاه اکنون "
            "عمومی/در دسترس است؟» است."
        ),
    )

    onboarding_required_at = models.DateTimeField(
        "زمان الزامِ راه‌اندازیِ اولیه",
        null=True, blank=True,
        help_text=(
            "نشانهٔ پایدارِ «این فروشگاه از مسیرِ مدرنِ ثبت‌نام/ساخت در پورتال "
            "ساخته شده و باید پیش از عمومی‌شدن، آنبوردینگ را با «انتشار» تمام "
            "کند». فقط ``provisioning_service.provision_trial_store`` آن را "
            "هنگامِ ساخت مقداردهی می‌کند؛ فروشگاه‌هایِ قدیمی/ساخته‌شده به‌صورتِ "
            "دستی NULL می‌مانند و رفتارِ fail-open (ADR-65) آن‌ها دست‌نخورده است. "
            "تا وقتی این مقدار هست و ``onboarding_completed_at`` خالی است، "
            "``publication_service`` فروشگاه را غیرعمومی می‌داند — صرف‌نظر از "
            "وجود یا نبودِ اشتراک."
        ),
    )

    class OnboardingStage(models.TextChoices):
        IDENTITY = "identity", "معرفیِ فروشگاه"
        INDUSTRY = "industry", "انتخابِ صنف"
        TEMPLATE = "template", "قالبِ فروشگاه"
        BRANDING = "branding", "هویتِ بصری"
        REVIEW = "review", "بازبینی و انتشار"
        DONE = "done", "تکمیل‌شده"

    onboarding_stage = models.CharField(
        "مرحله‌ی جاریِ راه‌اندازی",
        max_length=20, choices=OnboardingStage.choices, default=OnboardingStage.IDENTITY,
        help_text=(
            "پیشرفتِ ویزاردِ آنبوردینگ (Section 5) — صرفاً برای هدایتِ مالک به "
            "همان‌جایی که رها کرده (save-progress)، نه یک قفلِ سخت‌گیرانه: "
            "مالک همیشه می‌تواند آزادانه به مراحلِ قبلی برگردد و آن‌ها را "
            "دوباره ویرایش کند. تنها گذرِ صریح از مرحله‌ی REVIEW است که "
            "``onboarding_completed_at`` را مقداردهی می‌کند."
        ),
    )

    deletion_requested_at = models.DateTimeField(
        "زمانِ درخواستِ حذف",
        null=True, blank=True,
        help_text=(
            "حذف همیشه نرم است (Section 14) — تا این‌جا مقداردهی شده، "
            "``status=CLOSED`` و فروشگاه غیرِ عمومی است، اما هیچ داده‌ای "
            "پاک نمی‌شود؛ فقط پس از رسیدنِ به "
            "``deletion_scheduled_purge_at``، دستورِ ``purge_deleted_stores`` "
            "می‌تواند واقعاً حذف کند."
        ),
    )
    deletion_requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="درخواست‌دهنده‌ی حذف", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="requested_store_deletions",
    )
    deletion_scheduled_purge_at = models.DateTimeField(
        "زمانِ برنامه‌ریزی‌شده‌ی پاک‌سازیِ نهایی",
        null=True, blank=True,
        help_text="از زمانِ درخواست به‌اضافه‌ی PlatformConfiguration.deletion_retention_days محاسبه می‌شود.",
    )
    pre_deletion_status = models.CharField(
        "وضعیتِ پیش از درخواستِ حذف",
        max_length=20, choices=Status.choices, blank=True, default="",
        help_text="برایِ بازگردانیِ دقیق در صورتِ لغوِ درخواستِ حذف (cancel_deletion).",
    )
    suspended_at = models.DateTimeField(
        "زمانِ تعلیق",
        null=True, blank=True,
        help_text=(
            "مقداردهی‌شده یعنی این Store توسطِ مدیرِ پلتفرم تعلیق شده — نگاه "
            "کنید به apps.stores.services.store_status_service. جدا از "
            "``status=SUSPENDED`` نگه‌داشته می‌شود تا زمان/دلیل/فاعلِ تعلیق "
            "حتی پس از فعال‌سازیِ دوباره هم در تاریخچه قابل‌بازیابی بماند."
        ),
    )
    suspended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="تعلیق‌کننده", on_delete=models.SET_NULL,
        null=True, blank=True, related_name="suspended_stores",
    )
    suspension_reason = models.CharField("دلیلِ تعلیق", max_length=300, blank=True, default="")

    class Meta:
        verbose_name = "فروشگاه"
        verbose_name_plural = "فروشگاه‌ها"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def _is_sealed_internal_platform_store_record(self):
        from .internal_store import (
            PLATFORM_MASTER_STORE_SLUG,
            PLATFORM_MASTER_STORE_SUBDOMAIN,
        )

        return (
            self.slug == PLATFORM_MASTER_STORE_SLUG
            and self.admin_subdomain == PLATFORM_MASTER_STORE_SUBDOMAIN
            and self.status == self.Status.CLOSED
        )

    def clean(self):
        super().clean()
        if self.admin_subdomain and not self._is_sealed_internal_platform_store_record():
            try:
                self.admin_subdomain = normalize_admin_subdomain(self.admin_subdomain)
            except ValidationError as exc:
                raise ValidationError({"admin_subdomain": exc.messages}) from exc

    def _fallback_admin_subdomain(self):
        """A deterministic, always-valid ``admin_subdomain`` derived from
        this Store, used only when the caller didn't supply one explicitly.

        Tries the Store's own ``slug`` first (already globally unique, so
        this can only collide with itself); ``slug`` is ``allow_unicode=True``
        though, so a Persian/non-ASCII slug can't pass
        ``normalize_admin_subdomain`` (which must stay a plain DNS label) —
        in that case, falls back to a ``public_id``-derived label instead of
        guessing a transliteration. This exists so ordinary
        ``Store.objects.create(name=..., slug=...)`` call sites (throughout
        the existing test suite and any future provisioning code that
        doesn't care about the exact admin host yet) keep working without
        every caller needing to invent one; a merchant-onboarding flow can
        always set an explicit, merchant-chosen value later.
        """
        try:
            return normalize_admin_subdomain(self.slug)
        except ValidationError:
            return f"store-{self.public_id.hex[:12]}"

    def _fallback_platform_code(self):
        """A deterministic ``platform_code`` derived from this Store's own
        ``public_id``, used only when the caller didn't supply one
        explicitly — mirrors ``_fallback_admin_subdomain``'s precedent
        (ADR-94). No DB query is needed (unlike the real, careful path):
        ``public_id`` is already DB-unique, and this is a lossy, order-
        preserving-free mapping of its bits into the platform-code alphabet,
        so a collision is exactly as astronomically unlikely as
        ``_fallback_admin_subdomain``'s own ``public_id.hex[:12]`` fallback
        already is — and just as fail-closed (``IntegrityError``) in the
        practically-impossible event of one. Real trial provisioning
        (``apps.stores.services.platform_code_service.
        generate_unique_platform_code``) always generates and existence-
        checks a fresh code explicitly instead of relying on this.
        """
        alphabet = settings.RASTISI_PLATFORM_CODE_ALPHABET
        length = settings.RASTISI_PLATFORM_CODE_LENGTH
        base = len(alphabet)
        remaining = self.public_id.int
        chars = []
        for _ in range(length):
            remaining, digit = divmod(remaining, base)
            chars.append(alphabet[digit])
        return "".join(chars)

    def save(self, *args, **kwargs):
        if self.admin_subdomain:
            if not self._is_sealed_internal_platform_store_record():
                self.admin_subdomain = normalize_admin_subdomain(self.admin_subdomain)
        else:
            self.admin_subdomain = self._fallback_admin_subdomain()
        if not self.platform_code:
            self.platform_code = self._fallback_platform_code()
        super().save(*args, **kwargs)


class StoreDomainMutationError(Exception):
    """Raised when a bulk/queryset write path would bypass StoreDomain's
    authoritative hostname normalization.

    ``StoreDomain.hostname`` must always be the normalized, canonical form
    produced by ``normalize_hostname``. ``QuerySet.update()`` issues a raw SQL
    UPDATE and ``QuerySet.bulk_create()`` issues a raw SQL INSERT — both
    bypass ``Model.save()``/``Model.clean()`` entirely, so without this guard
    either path could silently persist a raw, un-normalized, or
    differently-cased hostname and defeat the uniqueness guarantee. Use
    ``instance.save()`` (directly, or via ``StoreDomain.objects.create()``,
    which calls it) instead.
    """


def _verification_lifecycle_errors(instance):
    """Field-error dict for any StoreDomain verification-lifecycle incoherence.

    Mirrors the DB-level ``CheckConstraint``s declared on
    ``StoreDomain.Meta.constraints`` so ``clean()``/bulk validation raise an
    early, well-labeled ``ValidationError`` instead of relying only on a raw
    ``IntegrityError`` from the database. Rules enforced (see
    ``docs/architecture/SAAS_DOMAIN_DECISIONS.md`` ADR-5):

    * ``VERIFIED`` requires ``verified_at``.
    * Any non-``VERIFIED`` status must not retain ``verified_at``.
    * ``PENDING`` requires ``verification_requested_at``.
    * ``PENDING`` requires a non-empty ``verification_token``.
    """
    errors = {}
    status = instance.verification_status
    verified = instance.VerificationStatus.VERIFIED
    pending = instance.VerificationStatus.PENDING

    if status == verified and instance.verified_at is None:
        errors.setdefault("verified_at", []).append(
            "دامنه‌ی تأییدشده باید زمان تأیید داشته باشد."
        )
    if status != verified and instance.verified_at is not None:
        errors.setdefault("verified_at", []).append(
            "فقط دامنه‌ی تأییدشده می‌تواند زمان تأیید داشته باشد."
        )
    if status == pending and instance.verification_requested_at is None:
        errors.setdefault("verification_requested_at", []).append(
            "دامنه‌ی در انتظار تأیید باید زمان درخواست تأیید داشته باشد."
        )
    if status == pending and not instance.verification_token:
        errors.setdefault("verification_token", []).append(
            "دامنه‌ی در انتظار تأیید باید توکن تأیید داشته باشد."
        )
    if instance.retired_at is not None and instance.is_primary:
        errors.setdefault("retired_at", []).append(
            "دامنه‌ی بازنشسته نمی‌تواند هم‌زمان دامنه‌ی اصلی باشد."
        )
    if getattr(instance, "released_at", None) is not None:
        if status == verified or instance.verified_at is not None:
            errors.setdefault("released_at", []).append(
                "دامنه‌ی تأییدشده نمی‌تواند به‌عنوان رزرو تأییدنشده آزاد شود."
            )
        if instance.is_primary:
            errors.setdefault("released_at", []).append(
                "دامنه‌ی اصلی نمی‌تواند آزاد شود."
            )
        if instance.retired_at is not None:
            errors.setdefault("released_at", []).append(
                "دامنه‌ی بازنشسته نمی‌تواند آزاد شود."
            )
    return errors


def _normalize_and_validate_domain(instance):
    """Normalize ``hostname`` and validate verification-lifecycle coherence.

    Shared by ``StoreDomain.clean()`` and ``StoreDomainQuerySet.bulk_create()``
    so there is exactly one place that decides what counts as a valid
    StoreDomain, instead of two independently-maintained copies of the same
    rules that could drift apart.
    """
    errors = {}

    if instance.hostname:
        try:
            instance.hostname = normalize_hostname(instance.hostname)
        except ValidationError as exc:
            errors["hostname"] = exc.messages

    errors.update(_verification_lifecycle_errors(instance))

    if errors:
        raise ValidationError(errors)


class StoreDomainQuerySet(models.QuerySet):
    """Enforces StoreDomain's hostname-normalization guarantee on bulk paths.

    This is deliberately narrow: it does not turn ``StoreDomain.objects``
    into a tenant-scoping default manager (it never filters rows by Store),
    it only protects the ``hostname`` write path, which is the one field
    whose canonical form cannot be expressed as a plain database constraint.
    """

    def update(self, **kwargs):
        if "hostname" in kwargs:
            raise StoreDomainMutationError(
                "hostname را نمی‌توان مستقیماً با update() تغییر داد؛ "
                "چون این مسیر نرمال‌سازی instance.save() را دور می‌زند. "
                "از instance.save() استفاده کنید."
            )
        return super().update(**kwargs)

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        for obj in objs:
            _normalize_and_validate_domain(obj)
        return super().bulk_create(objs, *args, **kwargs)


StoreDomainManager = models.Manager.from_queryset(StoreDomainQuerySet)


class StoreDomain(StoresTimestampedModel):
    """A hostname bound to a Store.

    ``hostname`` always holds the normalized, canonical form produced by
    ``apps.stores.hostnames.normalize_hostname`` — never a raw URL. This is
    enforced on every write path this app exposes:

    * ``instance.save()`` and ``full_clean()`` normalize/validate directly.
    * ``StoreDomain.objects.bulk_create()`` normalizes and validates every
      instance before insertion (``StoreDomainQuerySet.bulk_create``).
    * ``StoreDomain.objects.filter(...).update(hostname=...)`` is rejected
      outright with ``StoreDomainMutationError``, because a raw SQL UPDATE
      cannot re-run the Python-level IDNA normalization.

    See ``docs/architecture/SAAS_DOMAIN_DECISIONS.md`` (ADR-4, ADR-5) for the
    normalization and verification-lifecycle decisions. This model does not
    implement DNS/HTTP verification networking or request-time host
    resolution — those are later, separate PRs.
    """

    objects = StoreDomainManager()

    @property
    def ownership_proved(self):
        return self.verification_status in (self.VerificationStatus.PROVED, self.VerificationStatus.VERIFIED)


    class VerificationStatus(models.TextChoices):
        UNVERIFIED = "unverified", "تأییدنشده"
        PENDING = "pending", "در انتظار تأیید"
        PROVED = "proved", "مالکیت ثابت شده"
        VERIFIED = "verified", "تأییدشده"
        FAILED = "failed", "ناموفق"

    class RoutingStatus(models.TextChoices):
        UNCHECKED = "unchecked", "بررسی‌نشده"
        CONNECTED = "connected", "متصل"
        NOT_CONNECTED = "not_connected", "متصل نیست"

    class TlsStatus(models.TextChoices):
        UNCHECKED = "unchecked", "بررسی‌نشده"
        READY = "ready", "آماده"
        NOT_READY = "not_ready", "آماده نیست"

    class DomainType(models.TextChoices):
        GENERATED_TRIAL = "generated_trial", "زیردامنه‌ی آزمایشی خودکار"
        PLATFORM_SUBDOMAIN = "platform_subdomain", "زیردامنه‌ی انتخابی روی rastisi.ir"
        CUSTOM_DOMAIN = "custom_domain", "دامنه‌ی اختصاصی"

    store = models.ForeignKey(
        Store,
        verbose_name="فروشگاه",
        on_delete=models.CASCADE,
        related_name="domains",
    )
    hostname = models.CharField(
        "نام میزبان",
        max_length=253,
        unique=True,
        help_text="نام میزبان نرمال‌شده (بدون پروتکل/مسیر/پورت).",
    )
    is_primary = models.BooleanField("دامنه‌ی اصلی", default=False)
    domain_type = models.CharField(
        "نوع دامنه",
        max_length=20,
        choices=DomainType.choices,
        default=DomainType.CUSTOM_DOMAIN,
        db_index=True,
        help_text=(
            "توصیفی است، نه تعیین‌کننده‌ی مسیریابی (ADR-95) — واجد شرایط "
            "بودن برای مسیریابی همچنان فقط از verification_status/Store."
            "status می‌آید. زیردامنه‌های آزمایشی/انتخابی روی rastisi.ir از "
            "ابتدا verified ساخته می‌شوند چون Rastisi خودش مالک DNS آن "
            "زیردامنه‌هاست؛ فقط custom_domain مسیر تأیید واقعی را طی می‌کند."
        ),
    )
    retired_at = models.DateTimeField(
        "زمان بازنشستگی",
        null=True, blank=True,
        help_text=(
            "وقتی مقداردهی شده، این نام میزبان دیگر هرگز چیزی نمایش نمی‌دهد "
            "— نه محتوای فروشگاه، نه تغییرمسیر (ADR-101؛ جایگزینِ رفتارِ "
            "تغییرمسیرِ همیشگیِ ADR-96 که کنار گذاشته شد). درخواست به این "
            "نام میزبان یک پاسخِ امنِ «غیرفعال/یافت‌نشد» می‌گیرد "
            "(domain_is_eligible_for_routing این ردیف را واجد شرایط "
            "نمی‌داند). ردیف هرگز حذف نمی‌شود و hostname برای همیشه یکتا "
            "می‌ماند — پس این نام میزبان هرگز به فروشگاه دیگری واگذار "
            "نمی‌شود، فقط دیگر به هیچ‌جا نمی‌رود."
        ),
    )

    verification_status = models.CharField(
        "وضعیت تأیید",
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.UNVERIFIED,
        db_index=True,
    )
    verification_token = models.CharField(
        "توکن تأیید", max_length=64, blank=True, default=""
    )
    verification_requested_at = models.DateTimeField(
        "زمان درخواست تأیید", null=True, blank=True
    )
    verification_expires_at = models.DateTimeField(
        "زمان انقضای توکن تأیید", null=True, blank=True
    )
    verified_at = models.DateTimeField("زمان تأیید", null=True, blank=True)
    released_at = models.DateTimeField(
        "زمان آزادسازی رزرو تأییدنشده",
        null=True, blank=True,
        help_text=(
            "فقط برای رزروهای دامنه‌ی اختصاصیِ هرگزتأییدنشده که پس از انقضای TTL یا "
            "اثباتِ مالکیتِ تازه‌ی مالکِ واقعی آزاد شده‌اند؛ ردیف برای حفظِ تاریخچه‌ی "
            "DomainAssistRequest/DomainAssistMessage و لاگ ممیزی در دیتابیس باقی می‌ماند."
        ),
    )

    routing_status = models.CharField(
        "وضعیت اتصال DNS",
        max_length=20,
        choices=RoutingStatus.choices,
        default=RoutingStatus.UNCHECKED,
        db_index=True,
        help_text="نتیجه آخرین بررسی اینکه A/CNAME دامنه واقعاً به زیرساخت RastiSi اشاره می‌کند.",
    )
    routing_checked_at = models.DateTimeField(
        "زمان آخرین بررسی اتصال DNS", null=True, blank=True
    )
    tls_status = models.CharField(
        "وضعیت TLS",
        max_length=20,
        choices=TlsStatus.choices,
        default=TlsStatus.UNCHECKED,
        db_index=True,
        help_text="نتیجه آخرین handshake واقعی HTTPS برای همین hostname.",
    )
    tls_checked_at = models.DateTimeField(
        "زمان آخرین بررسی TLS", null=True, blank=True
    )
    tls_certificate_expires_at = models.DateTimeField(
        "زمان انقضای گواهی TLS", null=True, blank=True
    )

    class Meta:
        verbose_name = "دامنه‌ی فروشگاه"
        verbose_name_plural = "دامنه‌های فروشگاه"
        ordering = ["store", "-is_primary", "hostname"]
        constraints = [
            models.UniqueConstraint(
                fields=["store"],
                condition=models.Q(is_primary=True),
                name="uniq_primary_domain_per_store",
            ),
            models.UniqueConstraint(
                fields=["verification_token"],
                condition=~models.Q(verification_token=""),
                name="uniq_verification_token_when_set",
            ),
            models.CheckConstraint(
                check=~models.Q(verification_status="verified")
                | models.Q(verified_at__isnull=False),
                name="verified_status_requires_verified_at",
            ),
            models.CheckConstraint(
                check=models.Q(verification_status="verified")
                | models.Q(verified_at__isnull=True),
                name="only_verified_domains_have_verified_at",
            ),
            models.CheckConstraint(
                check=~models.Q(verification_status="pending")
                | models.Q(verification_requested_at__isnull=False),
                name="pending_status_requires_verification_requested_at",
            ),
            models.CheckConstraint(
                check=~models.Q(verification_status="pending")
                | ~models.Q(verification_token=""),
                name="pending_status_requires_verification_token",
            ),
            models.CheckConstraint(
                check=models.Q(retired_at__isnull=True) | models.Q(is_primary=False),
                name="retired_domain_is_never_primary",
            ),
            models.CheckConstraint(condition=models.Q(released_at=None), name="operational_domain_only"),
        ]
        indexes = [
            models.Index(fields=["store", "is_primary"], name="idx_domain_store_primary"),
        ]

    def __str__(self):
        marker = " (اصلی)" if self.is_primary else ""
        return f"{self.hostname}{marker}"

    def clean(self):
        super().clean()
        _normalize_and_validate_domain(self)

    def save(self, *args, **kwargs):
        if self.hostname:
            self.hostname = normalize_hostname(self.hostname)
        super().save(*args, **kwargs)


class StoreMembership(StoresTimestampedModel):
    """The authoritative link between a User and a Store, carrying a role.

    Store ownership is represented exclusively through an active
    ``StoreMembership`` row with ``role=OWNER`` — ``Store`` has no separate
    ``owner`` field (ADR-2). This model establishes the data shape and its
    core invariants only; invitation delivery, tokenized acceptance, owner
    transfer, authorization decorators, and dashboard integration are later,
    separate PRs.

    ``user`` uses ``on_delete=PROTECT``, not ``CASCADE``: since ownership
    lives exclusively in this table, silently deleting a User's membership
    rows as a side effect of deleting the User could delete a Store's only
    active Owner membership without anyone deciding that should happen,
    leaving the Store orphaned. Formal account deletion for a user who holds
    one or more memberships therefore requires a future, explicit
    membership-revocation/ownership-transfer service to run first — this PR
    does not implement that service, so such a deletion currently raises
    ``ProtectedError`` and must be handled by the caller.
    """

    class Role(models.TextChoices):
        OWNER = "owner", "مالک"
        ADMINISTRATOR = "administrator", "مدیر"
        CATALOG_MANAGER = "catalog_manager", "مدیر کاتالوگ"
        ORDER_MANAGER = "order_manager", "مدیر سفارش‌ها"
        CONTENT_EDITOR = "content_editor", "ویرایشگر محتوا"
        ANALYST = "analyst", "تحلیلگر"

    class MembershipStatus(models.TextChoices):
        INVITED = "invited", "دعوت‌شده"
        ACTIVE = "active", "فعال"
        REVOKED = "revoked", "لغوشده"

    store = models.ForeignKey(
        Store,
        verbose_name="فروشگاه",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="کاربر",
        on_delete=models.PROTECT,
        related_name="store_memberships",
    )
    role = models.CharField("نقش", max_length=20, choices=Role.choices)
    # Null preserves existing role behavior; a list is an explicit permission snapshot.
    permission_snapshot = models.JSONField(null=True, blank=True, default=None)
    operation_snapshot = models.JSONField(null=True, blank=True, default=None)
    status = models.CharField(
        "وضعیت عضویت",
        max_length=10,
        choices=MembershipStatus.choices,
        default=MembershipStatus.INVITED,
        db_index=True,
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="دعوت‌کننده",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="store_invitations_sent",
    )
    invited_at = models.DateTimeField("زمان دعوت", auto_now_add=True)
    accepted_at = models.DateTimeField("زمان پذیرش", null=True, blank=True)
    revoked_at = models.DateTimeField("زمان لغو", null=True, blank=True)

    class Meta:
        verbose_name = "عضویت در فروشگاه"
        verbose_name_plural = "عضویت‌های فروشگاه"
        ordering = ["store", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["store", "user"], name="uniq_membership_per_store_user"
            ),
            models.UniqueConstraint(
                fields=["store"],
                condition=models.Q(role="owner", status="active"),
                name="uniq_active_owner_per_store",
            ),
            models.CheckConstraint(
                check=~models.Q(status="active") | models.Q(accepted_at__isnull=False),
                name="active_membership_requires_accepted_at",
            ),
            models.CheckConstraint(
                check=~models.Q(status="revoked") | models.Q(revoked_at__isnull=False),
                name="revoked_membership_requires_revoked_at",
            ),
        ]

    def __str__(self):
        return f"{self.user} @ {self.store} ({self.get_role_display()})"

    def clean(self):
        super().clean()
        errors = {}

        if self.status == self.MembershipStatus.ACTIVE and self.accepted_at is None:
            errors["accepted_at"] = "عضویت فعال باید زمان پذیرش داشته باشد."
        if self.status == self.MembershipStatus.REVOKED and self.revoked_at is None:
            errors["revoked_at"] = "عضویت لغوشده باید زمان لغو داشته باشد."

        if errors:
            raise ValidationError(errors)


class StoreOwnershipTransfer(StoresTimestampedModel):
    """انتقالِ مالکیتِ فروشگاه (Section 15) — دوطرفه و هر دو طرف OTP-گیت:
    مالکِ فعلی با تأییدِ گام‌دومِ خودش (action=``store_ownership_transfer``)
    درخواست را می‌سازد، و طرفِ مقابل با OTPِ خودش (شماره‌ی مقصد، نه شماره‌ی
    مالکِ فعلی) آن را می‌پذیرد — تا زمانِ پذیرشِ واقعی هیچ عضویتی تغییر
    نمی‌کند."""

    class Status(models.TextChoices):
        PENDING = "pending", "در انتظارِ پذیرش"
        COMPLETED = "completed", "انجام‌شده"
        EXPIRED = "expired", "منقضی‌شده"
        CANCELLED = "cancelled", "لغوشده"

    store = models.ForeignKey(
        Store, verbose_name="فروشگاه", on_delete=models.CASCADE, related_name="ownership_transfers",
    )
    initiated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="آغازکننده", on_delete=models.PROTECT,
        related_name="ownership_transfers_initiated",
    )
    target_phone = models.CharField("موبایلِ مالکِ جدید", max_length=15)
    token = models.CharField("توکنِ پذیرش", max_length=32, unique=True, editable=False)
    status = models.CharField("وضعیت", max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    expires_at = models.DateTimeField("زمانِ انقضا")
    completed_at = models.DateTimeField("زمانِ تکمیل", null=True, blank=True)
    cancelled_at = models.DateTimeField("زمانِ لغو", null=True, blank=True)

    class Meta:
        verbose_name = "انتقالِ مالکیتِ فروشگاه"
        verbose_name_plural = "انتقال‌هایِ مالکیتِ فروشگاه"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["store"], condition=models.Q(status="pending"),
                name="uniq_pending_ownership_transfer_per_store",
            ),
        ]

    def __str__(self):
        return f"{self.store.slug} → {self.target_phone} ({self.get_status_display()})"

    def save(self, *args, **kwargs):
        if not self.token:
            import secrets

            self.token = secrets.token_hex(16)
        super().save(*args, **kwargs)

    @property
    def is_expired(self) -> bool:
        from django.utils import timezone

        return timezone.now() >= self.expires_at


class StoreIntegrationConnection(StoresTimestampedModel):
    """اتصالِ یک Store به یک یکپارچه‌سازیِ بیرونیِ ساده (eNamad، Torob،
    Google Analytics، Google Tag Manager، پیکسلِ تبلیغاتی) — نگاه کنید به
    ``apps.stores.integrations.registry`` برایِ فهرستِ کاملِ Providerها.

    درگاه‌های پرداخت/اقساط (ZarinPal، SnappPay، Zibal، ...) اینجا نیستند —
    آن‌ها یک چرخه‌ی تراکنشیِ کامل دارند و از الگویِ اثبات‌شده‌ی
    ``apps.orders.models.PaymentGatewayConfig``/``apps.orders.gateways``
    استفاده می‌کنند؛ این مدل فقط برایِ یکپارچه‌سازی‌هایی است که صرفاً یک
    شناسه/کد نیاز دارند، نه یک تراکنشِ مالی.

    اعتبارنامه‌ها دقیقاً همان الگویِ
    ``PaymentGatewayConfig.encrypted_credentials`` را دارند (یک JSON
    رمزنگاری‌شده با ``apps.orders.encryption``، بازاستفاده‌شده نه تکرار)."""

    store = models.ForeignKey(
        Store, verbose_name="فروشگاه", on_delete=models.CASCADE, related_name="integration_connections",
    )
    provider_code = models.CharField("کدِ Provider", max_length=40)
    is_active = models.BooleanField("فعال", default=False)
    encrypted_credentials = models.TextField(
        "اعتبارنامه‌ی رمزنگاری‌شده", blank=True, default="",
        help_text="مقدارِ رمزنگاری‌شده — هرگز مستقیم خوانده نمی‌شود",
    )
    last_tested_at = models.DateTimeField("آخرین تستِ اتصال", null=True, blank=True)
    last_test_result = models.CharField("نتیجه‌ی آخرین تست", max_length=10, blank=True, default="")
    last_test_message = models.CharField("پیامِ آخرین تست", max_length=300, blank=True, default="")
    connected_at = models.DateTimeField("زمانِ اتصال", null=True, blank=True)

    class Meta:
        verbose_name = "اتصالِ یکپارچه‌سازیِ فروشگاه"
        verbose_name_plural = "اتصال‌هایِ یکپارچه‌سازیِ فروشگاه"
        constraints = [
            models.UniqueConstraint(fields=["store", "provider_code"], name="uniq_integration_per_store_provider"),
        ]

    def __str__(self):
        return f"{self.store.slug} ← {self.provider_code}"

    def get_credentials(self) -> dict:
        import json

        from apps.orders.encryption import decrypt_credential

        if not self.encrypted_credentials:
            return {}
        plaintext = decrypt_credential(self.encrypted_credentials)
        if not plaintext:
            return {}
        try:
            return json.loads(plaintext)
        except (json.JSONDecodeError, TypeError):
            return {}

    def set_credentials(self, credentials: dict) -> None:
        import json

        from apps.orders.encryption import encrypt_credential

        clean = {k: v for k, v in (credentials or {}).items() if v}
        self.encrypted_credentials = encrypt_credential(json.dumps(clean, ensure_ascii=False)) if clean else ""


class DomainInfrastructure(StoresTimestampedModel):
    """Edge (Nginx/TLS) state of one custom domain, written only by the provisioning services.

    One row per ``StoreDomain``. It records what the privileged edge agent
    reported; it never grants routing by itself (see ``domain_policy``).
    ``adopted_at`` marks a legacy, manually provisioned domain that an operator
    reviewed with ``reconcile_custom_domains`` (no certificate is reissued).
    """

    class State(models.TextChoices):
        NOT_PROVISIONED = "not_provisioned"
        CONFIG_PENDING = "config_pending"
        HTTP_READY = "http_ready"
        CERTIFICATE_PENDING = "certificate_pending"
        CERTIFICATE_READY = "certificate_ready"
        FAILED = "failed"
        REMOVING = "removing"
        REMOVED = "removed"

    #: Explicit, tested transition table. ``FAILED`` is retryable, ``REMOVED`` is re-provisionable.
    ALLOWED_TRANSITIONS = {
        "not_provisioned": {"config_pending", "certificate_ready", "removed"},
        "config_pending": {"http_ready", "certificate_pending", "certificate_ready", "failed", "removing"},
        "http_ready": {"certificate_pending", "certificate_ready", "failed", "removing", "config_pending"},
        "certificate_pending": {"certificate_ready", "failed", "removing", "config_pending"},
        "certificate_ready": {"config_pending", "failed", "removing"},
        "failed": {"config_pending", "removing", "certificate_ready"},
        "removing": {"removed", "failed"},
        "removed": {"config_pending"},
    }

    period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    domain = models.OneToOneField(StoreDomain, null=True, on_delete=models.PROTECT, related_name="infrastructure")
    state = models.CharField(max_length=24, choices=State.choices, default=State.NOT_PROVISIONED, db_index=True)
    config_sha256 = models.CharField(max_length=64, blank=True, default="")
    certificate_fingerprint_sha256 = models.CharField(max_length=64, blank=True, default="")
    certificate_not_before = models.DateTimeField(null=True, blank=True)
    certificate_not_after = models.DateTimeField(null=True, blank=True, db_index=True)
    certificate_issuer = models.CharField(max_length=255, blank=True, default="")
    served_certificate_verified_at = models.DateTimeField(null=True, blank=True)
    renewal_failures = models.PositiveSmallIntegerField(default=0)
    next_renewal_attempt_at = models.DateTimeField(null=True, blank=True)
    last_error_category = models.CharField(max_length=40, blank=True, default="")
    last_error_message = models.CharField(max_length=255, blank=True, default="")
    manual_config_detected = models.BooleanField(default=False)
    adopted_at = models.DateTimeField(null=True, blank=True)
    adoption_note = models.CharField(max_length=255, blank=True, default="")
    # Automatic DNS propagation monitoring (Phase 3.7). Never changes ownership: a lookup failure only reschedules.
    dns_monitor_state = models.CharField(max_length=16, default="idle", db_index=True)
    dns_next_check_at = models.DateTimeField(null=True, blank=True, db_index=True)
    dns_check_attempts = models.PositiveSmallIntegerField(default=0)
    dns_last_checked_at = models.DateTimeField(null=True, blank=True)
    dns_last_ok_at = models.DateTimeField(null=True, blank=True)
    dns_last_issue_code = models.CharField(max_length=40, blank=True, default="")
    dns_monitor_expires_at = models.DateTimeField(null=True, blank=True)
    # Operations center (Phase 5)
    dns_provider_code = models.CharField(max_length=40, blank=True, default="")
    dns_provider_confidence = models.CharField(max_length=8, blank=True, default="")
    suspended_at = models.DateTimeField(null=True, blank=True, db_index=True)
    suspension_reason = models.CharField(max_length=32, blank=True, default="")
    dns_last_summary = models.JSONField(default=dict, blank=True)
    # Continuous post-activation health (Phase 8). Confirmed state changes only after consecutive observations (no flapping alerts).
    health_state = models.CharField(max_length=12, blank=True, default="", db_index=True)   # "" (never checked) | healthy | degraded | down
    health_issue_code = models.CharField(max_length=40, blank=True, default="")
    health_checked_at = models.DateTimeField(null=True, blank=True)
    health_dns_checked_at = models.DateTimeField(null=True, blank=True)
    health_next_check_at = models.DateTimeField(null=True, blank=True, db_index=True)
    health_failures = models.PositiveSmallIntegerField(default=0)
    health_ok_streak = models.PositiveSmallIntegerField(default=0)
    health_last_ok_at = models.DateTimeField(null=True, blank=True)
    health_incident_started_at = models.DateTimeField(null=True, blank=True)
    #: When the CURRENT run of bad observations began (the first failure, not the third that confirms it): the incident's true start.
    health_failure_started_at = models.DateTimeField(null=True, blank=True)
    #: The provider the CUSTOMER chose in the wizard when detection was missing or uncertain. Selects a guide only; never a fact about DNS.
    customer_provider_code = models.CharField(max_length=40, blank=True, default="")
    #: Fencing counter: every provision/renew/remove request and every suspension bumps it; the privileged agent refuses any job
    #: whose generation is older than the per-host fence, so a stale operation can never undo a newer decision.
    edge_generation = models.PositiveIntegerField(default=0)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )

    class Meta:
        ordering = ["id"]
        permissions = [
            ("domain_center_view", "Can view the custom domain management center"),
            ("domain_center_operate", "Can run domain checks, provisioning and retries"),
            ("domain_center_suspend", "Can suspend, restore and disconnect custom domains"),
            ("domain_center_assign", "Can assign domain support specialists"),
            ("domain_center_audit", "Can read the domain operation audit trail"),
        ]

    def __str__(self):
        return f"{self.domain_id}:{self.state}"

    def transition_to(self, new_state, *, save=True):
        current = self.state
        if new_state == current:
            return self
        if new_state not in self.ALLOWED_TRANSITIONS.get(current, set()):
            raise ValidationError(f"illegal infrastructure transition {current} -> {new_state}")
        self.state = new_state
        if save:
            self.save(update_fields=["state", "updated_at"])
        return self


class DomainOperation(StoresTimestampedModel):
    """A durable, idempotent request for the edge agent (provision, renew, remove, inspect).

    At most one ``pending``/``submitted`` operation exists per (domain, kind),
    enforced by a partial unique index, so duplicate or concurrent requests
    collapse onto the same row.
    """

    class Kind(models.TextChoices):
        PROVISION = "provision"
        RENEW = "renew"
        REMOVE = "remove"
        INSPECT = "inspect"
        RESTORE = "restore"

    class Status(models.TextChoices):
        PENDING = "pending"
        SUBMITTED = "submitted"
        SUCCEEDED = "succeeded"
        FAILED = "failed"
        CANCELLED = "cancelled"
        EXPIRED = "expired"

    ACTIVE_STATUSES = ("pending", "submitted")

    operation_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    domain = models.ForeignKey(StoreDomain, null=True, on_delete=models.PROTECT, related_name="operations")
    hostname = models.CharField(max_length=253)
    kind = models.CharField(max_length=16, choices=Kind.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING, db_index=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
    )
    attempt = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField(default=6)
    generation = models.PositiveIntegerField(default=0)
    not_before = models.DateTimeField(default=timezone.now)
    submitted_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    error_category = models.CharField(max_length=40, blank=True, default="")
    error_message = models.CharField(max_length=255, blank=True, default="")
    result = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["domain", "kind"],
                condition=models.Q(status__in=["pending", "submitted"]),
                name="uniq_active_domain_operation_per_kind",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "not_before"], name="idx_domainop_status_due"),
        ]

    def __str__(self):
        return f"{self.kind}:{self.hostname}:{self.status}"


class DomainActivationGrant(StoresTimestampedModel):
    """Durable, single-use proof that THE OWNER gave the final go-ahead for exactly this store + domain.

    Issued only by ``domain_verification_service.issue_activation_grant`` after the owner-level step-up (OTP) of the current
    session was verified for this exact (store, domain) and consumed. ``activate_custom_domain`` re-reads and consumes it under row
    locks. Nothing staff-side, scheduled or provisioning-related can create a valid one: it is bound to the authenticated actor,
    expires, can be revoked (suspension, disconnection, retirement) and can never be used twice.
    """

    grant_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="+")
    period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    domain = models.ForeignKey(StoreDomain, null=True, on_delete=models.PROTECT, related_name="activation_grants")
    hostname = models.CharField(max_length=253)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reference = models.CharField(max_length=32)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["domain", "consumed_at"], name="idx_actgrant_domain_open")]

    def __str__(self):
        return f"{self.hostname}:{self.grant_id}"


class DomainAssistRequest(StoresTimestampedModel):
    """«Let RastiSi connect my domain for me» (Phase 6): a merchant's explicit, scoped, expiring request for help with the external DNS step.

    What it never is: a credential store. No password, token, recovery code or session cookie of the merchant's DNS/registrar account is
    ever collected or stored here (the service refuses messages that look like one). The authorization is a *scope*: the exact DNS
    records RastiSi may add or change for this hostname (ownership TXT, and A/AAAA/CNAME of the hostname itself). Anything else (MX,
    other hostnames, name servers, transfer locks) is outside it and refused by ``domain_assist_service.authorize_change``.
    Preferred methods, in order: delegated access with limited rights, a scoped one-time API token, a guided screen session.
    """

    class Method(models.TextChoices):
        DELEGATED_ACCESS = "delegated_access", "دسترسی تفویضی با سطح محدود"
        SCOPED_API = "scoped_api", "توکن API محدود و یک‌بارمصرف"
        SCREEN_SESSION = "screen_session", "جلسهٔ هدایت‌شده با اشتراک صفحه"

    class Status(models.TextChoices):
        REQUESTED = "requested", "ثبت شد"
        ASSIGNED = "assigned", "به کارشناس سپرده شد"
        IN_PROGRESS = "in_progress", "در حال انجام"
        AWAITING_CUSTOMER = "awaiting_customer", "منتظر پاسخ شما"
        COMPLETED = "completed", "انجام شد"
        DECLINED = "declined", "رد شد"
        CANCELLED = "cancelled", "لغو شد"
        EXPIRED = "expired", "منقضی شد"

    ACTIVE_STATUSES = ("requested", "assigned", "in_progress", "awaiting_customer")

    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="domain_assist_requests")
    period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    domain = models.ForeignKey(StoreDomain, null=True, on_delete=models.PROTECT, related_name="assist_requests")
    hostname = models.CharField(max_length=253)
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    method = models.CharField(max_length=24, choices=Method.choices)
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.REQUESTED, db_index=True)
    customer_note = models.CharField(max_length=500, blank=True, default="")
    #: the records this request authorizes: [{"type": "TXT", "name": "_rastisi-verify.shop.example.com"}, ...]; fixed at creation
    scope = models.JSONField(default=list)
    consented_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)
    closure_note = models.CharField(max_length=255, blank=True, default="")

    class ExternalAccess(models.TextChoices):
        """Honest state of the customer's EXTERNAL access (a delegated user, a scoped token, a shared screen). Closing this request ends
        RastiSi's authorization; it does not by itself revoke anything at the provider."""

        NOT_USED = "not_used", "دسترسی بیرونی استفاده نشده"
        IN_USE = "in_use", "دسترسی بیرونی در حال استفاده"
        REVOCATION_REQUIRED = "revocation_required", "لغو دسترسی بیرونی هنوز تأیید نشده"
        REVOKED_CONFIRMED = "revoked_confirmed", "لغو دسترسی بیرونی توسط مشتری تأیید شد"

    #: The DNS zone the customer approved (the authoritative zone observed when the request was made); provider writes must stay inside it.
    approved_zone = models.CharField(max_length=253, blank=True, default="")
    external_access = models.CharField(max_length=24, choices=ExternalAccess.choices, default=ExternalAccess.NOT_USED)
    external_access_updated_at = models.DateTimeField(null=True, blank=True)
    #: What was actually observed when the specialist declared the work done (ownership, routing, last DNS issue, provider read-back).
    completion_evidence = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["domain"], condition=models.Q(status__in=["requested", "assigned", "in_progress", "awaiting_customer"]),
                name="uniq_active_assist_per_domain",
            ),
        ]
        indexes = [models.Index(fields=["status", "expires_at"], name="idx_assist_status_expiry")]

    def __str__(self):
        return f"{self.hostname}:{self.status}"


class DomainAssistMessage(StoresTimestampedModel):
    """Plain-text conversation on an assist request. Text only (no attachments), bounded, credential-screened by the service."""

    class Role(models.TextChoices):
        CUSTOMER = "customer"
        SPECIALIST = "specialist"
        SYSTEM = "system"

    assist = models.ForeignKey(DomainAssistRequest, on_delete=models.PROTECT, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    role = models.CharField(max_length=12, choices=Role.choices)
    body = models.CharField(max_length=1000)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.assist_id}:{self.role}"


class DomainJobRun(StoresTimestampedModel):
    """One row per scheduled custom-domain job (``process_domain_edge``, ``check_domain_health``): the last start, the last SUCCESS, the last
    outcome and a bounded report. The Domain Center reads it to show «last successful processing cycle» and to size the health monitor from
    measured throughput. It is written by the jobs themselves and never read to make a routing, security or billing decision."""

    job = models.CharField(max_length=40, unique=True)
    last_started_at = models.DateTimeField(null=True, blank=True)
    last_finished_at = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=16, blank=True, default="")      # running | ok | failed
    consecutive_failures = models.PositiveSmallIntegerField(default=0)
    last_report = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return f"{self.job}:{self.last_status}"


class DomainOwnershipChallenge(StoresTimestampedModel):
    """Cryptographically random, time-limited, single-use DNS TXT ownership
    challenge bound to (store, actor, normalized hostname, purpose).

    Only the SHA-256 hex digest of the raw secret token is persisted in the
    database; the raw token is returned once when issued and verified via
    constant-time comparison + DNS TXT lookup outside any database transaction.
    """

    class Purpose(models.TextChoices):
        RECLAIM_UNVERIFIED = "reclaim_unverified", "بازپس‌گیری رزرو تأییدنشده با اثبات DNS"

    store = models.ForeignKey(
        Store,
        verbose_name="فروشگاه درخواست‌کننده",
        on_delete=models.PROTECT,
        related_name="domain_ownership_challenges",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="کاربر درخواست‌کننده",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="domain_ownership_challenges",
    )
    hostname = models.CharField("نام میزبان نرمال‌شده", max_length=253, db_index=True)
    purpose = models.CharField(
        "هدف چالش",
        max_length=32,
        choices=Purpose.choices,
        default=Purpose.RECLAIM_UNVERIFIED,
    )
    token_hash = models.CharField("هش SHA-256 توکن چالش", max_length=64, unique=True)
    expires_at = models.DateTimeField("زمان انقضای چالش")
    consumed_at = models.DateTimeField("زمان مصرف چالش", null=True, blank=True)
    invalidated_at = models.DateTimeField("زمان ابطال چالش", null=True, blank=True)
    source_period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    consumed_period = models.ForeignKey("DomainOwnershipPeriod", null=True, on_delete=models.PROTECT, related_name="+")
    consumed_domain = models.ForeignKey(
        StoreDomain,
        verbose_name="دامنه‌ی ایجادشده با این چالش",
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name="consumed_ownership_challenges",
    )

    class Meta:
        verbose_name = "چالش یک‌بارمصرف مالکیت دامنه"
        verbose_name_plural = "چالش‌های یک‌بارمصرف مالکیت دامنه"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["store", "hostname", "purpose"],
                condition=models.Q(consumed_at__isnull=True, invalidated_at__isnull=True),
                name="uniq_active_domain_ownership_challenge",
            ),
            models.CheckConstraint(
                check=models.Q(consumed_at__isnull=True) | models.Q(invalidated_at__isnull=True),
                name="challenge_not_both_consumed_and_invalidated",
            ),
        ]

    def __str__(self):
        return f"چالش {self.hostname} ({self.store_id})"


class HistoryQuerySet(models.QuerySet):
    def delete(self):
        raise ValidationError("Ownership history is retained.")


class RetainedHistory(models.Model):
    objects = HistoryQuerySet.as_manager()

    class Meta:
        abstract = True

    def delete(self, *args, **kwargs):
        raise ValidationError("Ownership history is retained.")


class DomainRegistry(StoresTimestampedModel, RetainedHistory):
    """Stable serialization point. The open period identifies the current holder."""
    hostname = models.CharField(max_length=253, unique=True)
    generation = models.PositiveBigIntegerField(default=0)
    edge_floor = models.PositiveBigIntegerField(default=0)

    def save(self, *args, **kwargs):
        self.hostname = normalize_hostname(self.hostname)
        super().save(*args, **kwargs)


class DomainOwnershipPeriod(StoresTimestampedModel, RetainedHistory):
    """Proof belongs to a particular reservation, never just to a hostname."""
    hostname = models.CharField(max_length=253)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="ownership_periods")
    current_domain = models.OneToOneField(StoreDomain, on_delete=models.PROTECT, null=True, related_name="ownership_period")
    original_domain_id = models.PositiveBigIntegerField(unique=True)
    generation = models.PositiveBigIntegerField()
    state = models.CharField(max_length=16)
    started_at = models.DateTimeField()
    reservation_expires_at = models.DateTimeField(null=True)
    verified_at = models.DateTimeField(null=True)
    ended_at = models.DateTimeField(null=True)
    release_reason = models.CharField(max_length=80, blank=True)
    requested_by_id = models.PositiveBigIntegerField(null=True)
    released_by_id = models.PositiveBigIntegerField(null=True)
    verification_method = models.CharField(max_length=32, blank=True)
    evidence = models.JSONField(default=dict)
    sender_identity_id = models.PositiveBigIntegerField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["hostname", "generation"], name="ownership_generation_unique"),
            models.UniqueConstraint(fields=["hostname"], condition=models.Q(ended_at=None), name="one_open_period"),
            models.CheckConstraint(condition=models.Q(generation__gte=1), name="positive_ownership_generation"),
            models.CheckConstraint(
                condition=(
                    models.Q(ended_at=None, current_domain=models.F("original_domain_id"), state__in=["reserved", "proved", "retired"])
                    & models.Q(current_domain__isnull=False)
                    | models.Q(ended_at__gte=models.F("started_at"), ended_at__isnull=False,
                               current_domain=None, state__in=["expired", "released"], verified_at=None)
                ), name="ownership_lifecycle"),
            models.CheckConstraint(condition=models.Q(reservation_expires_at=None) |
                                   models.Q(reservation_expires_at__gte=models.F("started_at")), name="reservation_dates"),
            models.CheckConstraint(condition=~models.Q(state="proved") | models.Q(verified_at__isnull=False),
                                   name="ownership_requires_proof_time"),
        ]


class DomainOwnershipEvent(RetainedHistory):
    period = models.ForeignKey(DomainOwnershipPeriod, on_delete=models.PROTECT, related_name="events")
    hostname = models.CharField(max_length=253)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="+")
    actor_id = models.PositiveBigIntegerField(null=True)
    event_type = models.CharField(max_length=48)
    occurred_at = models.DateTimeField(default=timezone.now)
    correlation_id = models.UUIDField(default=uuid.uuid4)
    source = models.CharField(max_length=40)
    reason = models.CharField(max_length=80, blank=True)
    previous_state = models.CharField(max_length=16, blank=True)
    new_state = models.CharField(max_length=16)
    evidence = models.JSONField(default=dict)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Ownership events are append-only.")
        kwargs["force_insert"] = True
        super().save(*args, **kwargs)


class FirstPasswordChange(models.Model):
    """Only newly provisioned staff identities must choose their own password."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    required_at = models.DateTimeField(auto_now_add=True)


class StoreAccessPreset(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="access_presets")
    name = models.CharField(max_length=80)
    permissions = models.JSONField(default=list)
    operations = models.JSONField(null=True, blank=True, default=None)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["store", "name"], name="uniq_store_access_preset")]


class ManagedAccessSession(models.Model):
    """Tracked administrative session; no raw session credential is persisted."""
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="managed_access_sessions")
    digest = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
