"""تولید ``Store.platform_code`` — شناسه‌ی ۹ نویسه‌ای پایدار (ADR-94).

از الفبای ``settings.RASTISI_PLATFORM_CODE_ALPHABET`` (بدون 0/o/1/l/i برای
جلوگیری از ابهام بصری) با retry امن در برابر برخورد استفاده می‌کند. این
ماژول فضای نام مشترک پلتفرم (``Store.platform_code``، ``Store.admin_subdomain``،
``StoreDomain``، ``DomainRegistry``، ``DomainOwnershipPeriod`` و برچسب‌های رزروشده)
را بررسی می‌کند تا تخصیص نشانی جایگزین یا ثبت فروشگاه جدید هرگز با هم تداخل نکنند.
"""

import secrets

from django.conf import settings

from apps.stores.hostnames import RESERVED_PLATFORM_SUBDOMAINS
from apps.stores.models import DomainOwnershipPeriod, DomainRegistry, Store, StoreDomain
from apps.stores.services.domain_namespace_service import platform_owned_hosts_for_label

_MAX_ATTEMPTS = 50


class PlatformCodeGenerationError(Exception):
    """پس از تلاش‌های مکرر، کد یکتای آزادی پیدا نشد (عملاً هرگز رخ نمی‌دهد)."""


def is_platform_code_available(
    candidate: str,
    *,
    exclude_store_id: int | None = None,
    ignore_registry_without_history: bool = False,
) -> bool:
    """Authoritative shared-namespace availability predicate across Store,
    StoreDomain, DomainRegistry, immutable DomainOwnershipPeriod history,
    admin-host labels, and reserved platform labels."""
    label = (candidate or "").strip().lower()
    if not label or label in RESERVED_PLATFORM_SUBDOMAINS:
        return False

    if Store.objects.filter(platform_code=label).exists():
        return False

    admin_qs = Store.objects.filter(admin_subdomain=label)
    if exclude_store_id is not None:
        admin_qs = admin_qs.exclude(pk=exclude_store_id)
    if admin_qs.exists():
        return False

    hosts = platform_owned_hosts_for_label(label)
    if not hosts:
        return False
    if StoreDomain.objects.filter(hostname__in=hosts).exists():
        return False
    if DomainOwnershipPeriod.objects.filter(hostname__in=hosts).exists():
        return False
    if ignore_registry_without_history:
        if DomainRegistry.objects.filter(hostname__in=hosts, generation__gt=0).exists():
            return False
    else:
        if DomainRegistry.objects.filter(hostname__in=hosts).exists():
            return False
    return True


def generate_unique_platform_code() -> str:
    alphabet = settings.RASTISI_PLATFORM_CODE_ALPHABET
    length = settings.RASTISI_PLATFORM_CODE_LENGTH
    for _attempt in range(_MAX_ATTEMPTS):
        candidate = "".join(secrets.choice(alphabet) for _ in range(length))
        if is_platform_code_available(candidate):
            return candidate
    raise PlatformCodeGenerationError(
        f"could not generate a unique platform_code after {_MAX_ATTEMPTS} attempts"
    )
