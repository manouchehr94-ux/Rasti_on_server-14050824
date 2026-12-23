"""Provider guidance for the customer's DNS step (Persian), as DATA: one entry per provider, each with its evidence status.

Principles (each asserted by tests):
* Nothing is invented. A step, a menu name, a screenshot or a link appears only when it comes from the provider's own documentation, which was
  read and recorded here (``sources`` with the review date). Today that is true for Cloudflare only. ParsPack, IranServer and MihanWebHost have
  NO verified guide: their official documentation could not be retrieved (the sites refused automated access), so their entries carry the
  generic, provider-neutral steps, say so on the page, and link only to the provider's site. When someone reads the official documentation
  they replace ``steps`` / ``sources`` and flip ``status`` to ``verified_official``: no code change.
* The customer may always choose the provider by hand (the detection of a provider is only evidence, often MEDIUM, and never shown as fact
  unless HIGH). An unknown provider gets the generic guide and the support-ticket text below.
* Screenshots: none ships. An entry may list one only with a source URL, the licence/permission and a review date.
* The ticket text (``support_ticket_text``) lets a customer who cannot or does not want to edit DNS themselves ask their provider's support to
  add the exact records. It needs no API, no credential and no cooperation agreement with the provider.
"""

from __future__ import annotations

from dataclasses import dataclass

VERIFIED = "verified_official"
PENDING = "pending_official_documentation"
GENERIC = "generic"
STATUSES = (VERIFIED, PENDING, GENERIC)

UNKNOWN_CODE = "unknown"


@dataclass(frozen=True)
class Source:
    title: str
    url: str
    reviewed_on: str


@dataclass(frozen=True)
class Screenshot:
    url: str
    caption: str
    source_url: str
    permission: str
    reviewed_on: str


@dataclass(frozen=True)
class Guide:
    code: str
    name_fa: str
    status: str
    status_note: str
    site_url: str = ""
    panel_url: str = ""
    panel_url_verified: bool = False
    sources: tuple = ()
    steps: tuple = ()
    troubleshooting: tuple = ()
    screenshots: tuple = ()
    extra_field_notes: tuple = ()


#: Provider-neutral steps: true for every DNS panel because they describe the DNS records, not a panel's menus.
GENERIC_STEPS = (
    "وارد پنلی شوید که DNS دامنه شما در آن مدیریت می‌شود (جایی که سرورهای نام / Name Server دامنه به آن اشاره می‌کنند؛ اگر مطمئن نیستید، همین صفحه محل درست را نشان می‌دهد).",
    "بخش مدیریت رکوردهای DNS (گاهی «DNS»، «Zone Editor» یا «مدیریت رکورد») را باز کنید.",
    "برای هر ردیف جدول بالا یک رکورد جدید بسازید: «نوع» را انتخاب کنید و «نام» و «مقدار» را عیناً با دکمهٔ کپی وارد کنید.",
    "اگر رکوردی با همان نوع و همان نام از قبل وجود دارد، ردیف جدول همین صفحه می‌گوید آن را «اصلاح» کنید؛ رکوردهای دیگر را (مثلاً ایمیل) تغییر ندهید.",
    "ذخیره کنید و چند دقیقه صبر کنید؛ سپس در همین صفحه «بررسی وضعیت» را بزنید (انتشار DNS گاهی تا چند ساعت طول می‌کشد).",
)

GENERIC_TROUBLESHOOTING = (
    "نام را همان‌طور که در جدول آمده وارد کنید. اگر پنل فقط نام کامل می‌پذیرد از «نام کامل» و اگر نام نسبی می‌خواهد از «نام» استفاده کنید؛ هر دو در جدول هست.",
    "مقدار رکورد TXT را بدون گیومهٔ اضافه و بدون فاصلهٔ ابتدا و انتها وارد کنید (بعضی پنل‌ها گیومه را خودشان اضافه می‌کنند).",
    "نقطهٔ انتهای نام (مثل example.com.) را فقط وقتی وارد کنید که پنل صراحتاً بخواهد.",
    "برای دامنهٔ ریشه (بدون زیردامنه) معمولاً رکورد CNAME مجاز نیست؛ از رکورد A استفاده کنید.",
    "اگر سرویس CDN یا «پروکسی» روشن است، برای این رکوردها خاموش یا «فقط DNS» باشد، وگرنه گواهی امن صادر نمی‌شود.",
    "اگر بررسی بعد از ذخیره هنوز رکورد را نمی‌بیند: مقدار TTL قدیمی ممکن است تا مدتی نتیجهٔ قبلی را نگه دارد؛ کمی صبر و دوباره بررسی کنید.",
    "برای رکوردهای A/AAAA/CNAME همین نام، آدرس‌های قدیمیِ نامرتبط را اصلاح یا حذف کنید؛ اما رکوردهای TXT نامرتبط (مانند SPF/DKIM) و رکوردهای ایمیل (MX) را هرگز حذف نکنید.",
    "اگر به پنل DNS دسترسی ندارید یا مطمئن نیستید، «متن درخواست برای پشتیبانی» را کپی کنید و برای پشتیبانی سرویس خود بفرستید، یا از «کمک راستیسی» استفاده کنید.",
)

_PENDING_NOTE = ("راهنمای رسمی این سرویس هنوز بررسی و ثبت نشده است (سایت آن به دسترسی خودکار پاسخ نداد). به همین دلیل مراحل زیر عمومی است و نام منوها یا "
                 "دکمه‌های این پنل را ادعا نمی‌کند. با راهنمای این صفحه رکوردها را بسازید؛ اگر منوی پنل شما فرق داشت، از پشتیبانی سرویس بپرسید یا از «کمک راستیسی» استفاده کنید.")

GUIDES = {
    "cloudflare": Guide(
        code="cloudflare", name_fa="کلودفلر (Cloudflare)", status=VERIFIED,
        status_note="مراحل زیر از مستندات رسمی Cloudflare گرفته شده است (تاریخ بررسی در پایین).",
        site_url="https://www.cloudflare.com/", panel_url="https://dash.cloudflare.com/", panel_url_verified=True,
        sources=(
            Source("Create DNS records (Cloudflare DNS docs)", "https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-dns-records/", "2026-12-09"),
            Source("Proxy status (Cloudflare DNS docs)", "https://developers.cloudflare.com/dns/proxy-status/", "2026-12-09"),
            Source("Create zone apex record (Cloudflare DNS docs)", "https://developers.cloudflare.com/dns/manage-dns-records/how-to/create-zone-apex/", "2026-12-09"),
        ),
        steps=(
            "وارد داشبورد Cloudflare شوند و دامنهٔ خود را انتخاب کنید.",
            "صفحهٔ «DNS Records» را باز کنید و «Add record» را بزنید.",
            "«Type» را مطابق ردیف جدول انتخاب کنید (TXT یا A یا CNAME).",
            "«Name» را وارد کنید: برای دامنهٔ ریشه از «@» استفاده کنید؛ برای زیردامنه فقط نام نسبی (ستون «نام») کافی است.",
            "«Content» (برای A: آدرس IPv4، برای CNAME: مقصد، برای TXT: متن) را عیناً با دکمهٔ کپی وارد کنید.",
            "برای رکوردهای A و CNAME گزینهٔ «Proxy status» را روی «DNS only» (ابر خاکستری) بگذارید؛ رکورد TXT همیشه DNS only است.",
            "«Save» را بزنید و چند دقیقه بعد در همین صفحه «بررسی وضعیت» را بزنید.",
        ),
        troubleshooting=(
            "اگر ابر نارنجی (Proxied) روشن بماند، آدرس واقعی سرور دیده نمی‌شود و صدور گواهی امن شکست می‌خورد: آن را به «DNS only» تغییر دهید.",
            "برای دامنهٔ ریشه، Cloudflare می‌تواند CNAME را هم (با CNAME flattening) بپذیرد، اما راستیسی برای ریشه رکورد A را پیشنهاد می‌کند.",
            "اگر دامنه هنوز در Cloudflare «Active» نشده یا Name Serverهای آن در ثبت‌کننده عوض نشده، رکوردهای این پنل در اینترنت دیده نمی‌شوند.",
            *GENERIC_TROUBLESHOOTING[4:],
        ),
    ),
    "parspack": Guide(
        code="parspack", name_fa="پارس‌پک (ParsPack)", status=PENDING, status_note=_PENDING_NOTE,
        site_url="https://parspack.com", steps=GENERIC_STEPS, troubleshooting=GENERIC_TROUBLESHOOTING,
        extra_field_notes=("شناسایی این سرویس از روی Name Serverها فقط یک قرینه است؛ اگر DNS دامنه شما جای دیگری است، همان‌جا رکوردها را بسازید.",),
    ),
    "iranserver": Guide(
        code="iranserver", name_fa="ایران‌سرور (IranServer)", status=PENDING, status_note=_PENDING_NOTE,
        site_url="https://iranserver.com", steps=GENERIC_STEPS, troubleshooting=GENERIC_TROUBLESHOOTING,
    ),
    "mihanwebhost": Guide(
        code="mihanwebhost", name_fa="میهن‌وب‌هاست (MihanWebHost)", status=PENDING, status_note=_PENDING_NOTE,
        site_url="https://mihanwebhost.com", steps=GENERIC_STEPS, troubleshooting=GENERIC_TROUBLESHOOTING,
    ),
    UNKNOWN_CODE: Guide(
        code=UNKNOWN_CODE, name_fa="سرویس دیگر / نمی‌دانم", status=GENERIC,
        status_note="سرویس DNS شما شناخته نشد؛ راهنمای عمومی زیر برای هر پنلی درست است.", steps=GENERIC_STEPS, troubleshooting=GENERIC_TROUBLESHOOTING,
    ),
}

#: what the customer can pick (order shown in the page)
CHOICES = tuple((code, GUIDES[code].name_fa) for code in ("cloudflare", "parspack", "iranserver", "mihanwebhost", UNKNOWN_CODE))
CHOICE_CODES = frozenset(code for code, _ in CHOICES)


def effective_code(*, customer_choice: str = "", detected_code: str = "", detected_confidence: str = "") -> tuple[str, str]:
    """Which guide to show and why: ``(code, how)`` with how in ``customer`` | ``detected`` | ``none``. A customer's choice wins; a detection is
    used only when it is HIGH or MEDIUM (a LOW, owner-reported detection is never used) and a guide exists for it."""
    if customer_choice in CHOICE_CODES:
        return customer_choice, "customer"
    if detected_code in GUIDES and detected_code != UNKNOWN_CODE and detected_confidence in ("high", "medium"):
        return detected_code, "detected"
    return UNKNOWN_CODE, "none"


def support_ticket_text(hostname: str, records: list[dict]) -> str:
    """A ready-to-send message asking a provider's support to add the exact records. Built only from the records the platform derived."""
    lines = [f"سلام. لطفاً در تنظیمات DNS دامنهٔ {hostname} رکوردهای زیر را اضافه یا اصلاح کنید (هیچ رکورد دیگری، به‌ویژه ایمیل، تغییر نکند):", ""]
    for r in records:
        action = {"update": "اصلاح", "remove": "حذف"}.get(r.get("action", ""), "افزودن")
        ttl = r.get("ttl") or "300 (یا Auto)"
        lines.append(f"- {action}: نوع {r['type']} | نام: {r['host']} (نام کامل: {r['host_full']}) | مقدار: {r['value']} | TTL: {ttl}")
    lines += ["", "نکته: هیچ رمز عبور، کد پیامکی یا توکنی ارسال نشده و رکوردهای ایمیل/TXT دیگر نباید تغییر کنند.", "پس از انجام، لطفاً اعلام کنید. سپاس."]
    return "\n".join(lines)


def build_view(*, hostname: str, customer_choice: str, detected_code: str, detected_confidence: str, records: list[dict]) -> dict:
    """Everything the wizard needs to render the provider guide for one domain. ``records`` are the records of the CURRENT step."""
    code, how = effective_code(customer_choice=customer_choice, detected_code=detected_code, detected_confidence=detected_confidence)
    guide = GUIDES[code]
    return {
        "code": code, "name_fa": guide.name_fa, "how": how, "status": guide.status, "verified": guide.status == VERIFIED, "status_note": guide.status_note,
        "site_url": guide.site_url, "panel_url": guide.panel_url, "panel_url_verified": guide.panel_url_verified,
        "sources": [{"title": s.title, "url": s.url, "reviewed_on": s.reviewed_on} for s in guide.sources],
        "steps": list(guide.steps), "troubleshooting": list(guide.troubleshooting), "extra_notes": list(guide.extra_field_notes),
        "screenshots": [{"url": s.url, "caption": s.caption, "source_url": s.source_url, "permission": s.permission} for s in guide.screenshots],
        "field_map": [{"type": r["type"], "name": r["host"], "full_name": r["host_full"], "value": r["value"]} for r in records],
        "ticket_text": support_ticket_text(hostname, records) if records else "",
        "choices": [{"code": c, "name": n, "selected": c == (customer_choice if customer_choice in CHOICE_CODES else "")} for c, n in CHOICES],
        "customer_chose": how == "customer",
    }
