"""What a merchant sees: one simple status and only the external DNS actions that are still needed (Phase 4).

Pure presentation logic over ``StoreDomain``, ``DomainInfrastructure`` and the diagnostics in ``dns_diagnostics``. It reuses the
existing record-name helpers of ``domain_guide_service`` and the validated targets of ``connection_targets``; nothing here talks to
the network or changes state.

Principles enforced here (and tested):
* exact values are generated from the real domain, token and configured targets; no demonstration values;
* a step whose records are already correct is skipped; a wrong existing record is shown as "update this value", never "delete everything";
* changing name servers is never recommended as a default (``name_server_change`` is always False);
* provider-specific wording is shown only when a *verified* guide exists. Otherwise the generic guide is used and says so;
* raw DNS exceptions, addresses of internal systems and stack traces never reach the customer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils import timezone

from apps.stores.models import DomainInfrastructure, StoreDomain
from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import domain_guide_service as guide
from apps.stores.services.connection_targets import load_connection_targets
from apps.stores.services.domain_verification_service import VERIFICATION_VALUE_PREFIX

V = StoreDomain.VerificationStatus

# the ten semantic customer states (title, one-line detail)
STATES = {
    "request_received": ("درخواست شما ثبت شد", "دامنه شما در راستیسی ثبت شد و مرحله بعد به‌زودی آغاز می‌شود."),
    "awaiting_confirmation": ("در انتظار تأیید دامنه", "منتظر دیده شدن رکورد تأیید مالکیت هستیم. لازم نیست کاری انجام دهید."),
    "action_required": ("یک اقدام کوچک لازم است", "فقط یک تغییر کوتاه در تنظیمات DNS دامنه شما لازم است. مقدارها آماده کپی‌اند."),
    "checking": ("تنظیمات شما در حال بررسی است", "تغییرات شما ثبت شده است. بررسی به‌صورت خودکار ادامه دارد و نیازی به اقدام شما نیست."),
    "preparing_domain": ("دامنه شما در حال آماده‌سازی است", "راستیسی در حال آماده‌سازی دامنه شما است."),
    "preparing_secure": ("اتصال امن شما در حال آماده‌سازی است", "گواهی امن (SSL) به‌صورت خودکار صادر می‌شود. نیازی به اقدام شما نیست."),
    "ready_for_confirmation": ("آماده تأیید نهایی", "همه‌چیز آماده است. برای فعال‌شدن دامنه، تأیید نهایی را با کد پیامکی انجام دهید."),
    "active": ("دامنه شما فعال است", "فروشگاه شما با این دامنه و اتصال امن در دسترس است."),
    "resolving_problem": ("در حال رفع مشکل اتصال هستیم", "یک مشکل موقت پیش آمد. راستیسی خودکار دوباره تلاش می‌کند."),
    "support_required": ("نیاز به کمک پشتیبانی است", "این مورد با تلاش خودکار حل نشد. پشتیبانی راستیسی می‌تواند آن را برای شما انجام دهد."),
}


@dataclass(frozen=True)
class CustomerState:
    code: str
    title: str
    detail: str
    action_required: bool
    show_setup_guide: bool
    offer_assistance: bool


def customer_state(
    domain: StoreDomain, infra: DomainInfrastructure | None, issues=(), *, monitor_expired: bool = False, discovered: bool = False,
) -> CustomerState:
    """One of ten stable states. A merely transient DNS problem is never presented as the customer's fault."""
    issues = list(issues)
    verified = domain.verification_status == V.VERIFIED
    state = "request_received"
    if infra is not None and infra.suspended_at is not None:
        state = "support_required"
    elif (infra is not None and infra.state == DomainInfrastructure.State.FAILED) or monitor_expired:
        state = "support_required"
    elif verified and domain.is_primary and domain.retired_at is None:
        from apps.stores.services import domain_assist_service

        now_cs = timezone.now()
        cert_expired = domain.tls_certificate_expires_at is not None and domain.tls_certificate_expires_at <= now_cs
        bad_infra_state = infra is not None and infra.state in (
            DomainInfrastructure.State.FAILED,
            DomainInfrastructure.State.REMOVING,
            DomainInfrastructure.State.REMOVED,
        )
        unresolved = domain_assist_service.has_unresolved_writes_for_domain(domain)
        if bad_infra_state or (infra is not None and infra.health_state == "down") or cert_expired or unresolved:
            state = "support_required"
        elif (
            (infra is not None and infra.health_state == "degraded")
            or domain.routing_status == StoreDomain.RoutingStatus.NOT_CONNECTED
            or domain.tls_status == StoreDomain.TlsStatus.NOT_READY
        ):
            state = "resolving_problem"
        else:
            state = "active"
    elif not verified:
        if domain.verification_status == V.UNVERIFIED:
            state = "request_received"
        elif any(i.code in (dd.TXT_MISSING, dd.TXT_WRONG_VALUE) for i in issues) or (not issues and not discovered):
            state = "action_required"
        elif any(i.code in (dd.PROPAGATION_PENDING, dd.RESOLVER_INCONSISTENCY) for i in issues) or (not issues and discovered):
            state = "checking"
        else:
            state = "awaiting_confirmation"
    elif domain.routing_status != StoreDomain.RoutingStatus.CONNECTED:
        customer_fixable = [i for i in dd.blocking(issues) if i.code != dd.PLATFORM_CONFIG]
        if any(i.code == dd.PLATFORM_CONFIG for i in issues):
            state = "resolving_problem"
        elif customer_fixable or (not issues and not discovered):
            state = "action_required"
        else:
            state = "checking"
    else:
        infra_state = infra.state if infra else DomainInfrastructure.State.NOT_PROVISIONED
        S = DomainInfrastructure.State
        if domain.tls_status == StoreDomain.TlsStatus.READY and infra_state == S.CERTIFICATE_READY:
            state = "ready_for_confirmation"
        elif infra_state in (S.HTTP_READY, S.CERTIFICATE_PENDING):
            state = "preparing_secure"
        elif infra and infra.last_error_category and infra_state == S.CONFIG_PENDING:
            state = "resolving_problem"
        else:
            state = "preparing_domain"
    title, detail = STATES[state]
    return CustomerState(
        code=state, title=title, detail=detail, action_required=state in ("action_required", "ready_for_confirmation"),
        show_setup_guide=state not in ("active",),
        offer_assistance=state in ("action_required", "support_required", "resolving_problem"),
    )


@dataclass(frozen=True)
class DnsRecordInstruction:
    action: str         # create | update | remove
    type: str
    host: str           # relative host as most panels want it ("@", "shop", "_rastisi-verify.shop")
    host_full: str
    value: str
    ttl_note: str = "اگر پنل مقدار TTL می‌خواهد، ۳۰۰ ثانیه یا کمترین مقدار مجاز را بگذارید."
    replaces: str = ""  # the wrong value currently published, for "update this record"
    note: str = ""


@dataclass
class PlanStep:
    key: str            # ownership | routing
    status: str         # ok | create | update | conflict
    title: str
    records: list = field(default_factory=list)


@dataclass
class ConnectionPlan:
    steps: list
    provider_name: str = ""
    provider_is_verified_fact: bool = False
    guide_is_provider_specific: bool = False
    guide_title: str = "راهنمای عمومی"
    guide_lines: tuple = ()
    name_server_change: bool = False
    name_server_note: str = ""
    platform_error: str = ""

    @property
    def pending(self) -> list:
        return [s for s in self.steps if s.status != "ok"]

    @property
    def external_action_needed(self) -> bool:
        return bool(self.pending) and not self.platform_error


GENERIC_GUIDE = (
    "وارد پنل مدیریت DNS دامنه خود شوید؛ همان جایی که دامنه را خریده‌اید یا DNS آن را مدیریت می‌کنید.",
    "بخش «مدیریت DNS» یا «Zone / رکوردهای DNS» را باز کنید.",
    "برای هر ردیف جدول زیر، یک رکورد جدید با همان نوع، نام (Host) و مقدار بسازید؛ اگر رکوردی با همان نوع و نام وجود دارد، مقدار آن را عوض کنید.",
    "رکوردهای دیگر (مانند ایمیل MX، SPF یا DKIM) را تغییر ندهید یا حذف نکنید.",
    "ذخیره کنید. بقیه مراحل، شامل بررسی و صدور گواهی امن، خودکار انجام می‌شود.",
)
PROXY_NOTE = "اگر سرویس شما حالت «پروکسی» دارد (مثلاً ابر نارنجی در Cloudflare)، برای این رکورد آن را روی «فقط DNS» بگذارید."


def _observed(d: dd.DomainDiscovery | None, rtype: str) -> tuple:
    if d is None:
        return ()
    if rtype == "A":
        return tuple(d.terminal_a) if not d.cname_chain else ()
    if rtype == "AAAA":
        return tuple(d.terminal_aaaa) if not d.cname_chain else ()
    return tuple(d.cname_chain[:1])


def build_connection_plan(domain: StoreDomain, discovery: dd.DomainDiscovery | None = None, issues=()) -> ConnectionPlan:
    """The minimum external actions still needed. ``discovery=None`` (not checked yet) lists every required record."""
    issues = list(issues)
    codes = {i.code for i in issues}
    targets = load_connection_targets()
    hostname = domain.hostname
    steps: list[PlanStep] = []

    token_record = guide.txt_record(domain)
    if domain.verification_status != V.VERIFIED and token_record:
        txt_codes = codes & {dd.TXT_MISSING, dd.TXT_WRONG_VALUE}
        if txt_codes or discovery is None:
            status = "update" if dd.TXT_WRONG_VALUE in codes else "create"
        else:
            status = "ok"  # published (possibly still spreading): nothing for the customer to do
        steps.append(PlanStep("ownership", status, "تأیید مالکیت دامنه", [] if status == "ok" else [DnsRecordInstruction(
            action=status, type="TXT", host=token_record["host"], host_full=token_record["host_full"], value=token_record["value"],
            note="این رکورد فقط ثابت می‌کند دامنه مال شماست و روی سایت یا ایمیل شما اثری ندارد.",
        )]))

    routing = guide.routing_records(hostname)
    root = routing["is_root"]
    wanted: list[tuple] = []
    if targets.cname_target and not root:
        wanted.append(("CNAME", targets.cname_target))
    else:
        wanted += [("A", v) for v in targets.a_targets] + [("AAAA", v) for v in targets.aaaa_targets]
    routing_codes = codes & {dd.A_INCORRECT, dd.AAAA_INCORRECT, dd.CNAME_INCORRECT, dd.CNAME_LOOP, dd.CONFLICTING_RECORDS, dd.PROXY_UNVERIFIED}
    routed = domain.routing_status == StoreDomain.RoutingStatus.CONNECTED and not routing_codes
    if targets.configured and (not routed or discovery is None and domain.routing_status != StoreDomain.RoutingStatus.CONNECTED):
        records = []
        for rtype, value in wanted:
            seen = _observed(discovery, rtype)
            if value in seen:
                continue  # this record is already correct: nothing to do for it
            records.append(DnsRecordInstruction(
                action="update" if seen else "create", type=rtype, host=routing["host"], host_full=hostname, value=value,
                replaces=", ".join(seen), note=PROXY_NOTE if rtype in ("A", "CNAME") else "",
            ))
        if discovery is not None and not discovery.cname_chain and discovery.terminal_aaaa and not targets.aaaa_targets:
            records.append(DnsRecordInstruction(
                action="remove", type="AAAA", host=routing["host"], host_full=hostname, value=", ".join(discovery.terminal_aaaa),
                note="این آدرس IPv6 به سرور دیگری اشاره می‌کند و باعث می‌شود بعضی بازدیدکنندگان به راستیسی نرسند.",
            ))
        if not records:  # DNS is not accepted for a reason the per-record comparison cannot name (e.g. an unverified proxy): show the full set
            records = [
                DnsRecordInstruction(action="update", type=rtype, host=routing["host"], host_full=hostname, value=value, note=PROXY_NOTE)
                for rtype, value in wanted
            ]
        if dd.CONFLICTING_RECORDS in codes:
            status = "conflict"
        else:
            status = "update" if any(r.action in ("update", "remove") for r in records) else "create"
        steps.append(PlanStep("routing", status, "اتصال دامنه به فروشگاه", records))
    elif targets.configured:
        steps.append(PlanStep("routing", "ok", "اتصال دامنه به فروشگاه", []))

    provider = discovery.provider if discovery is not None else dd.dns_providers.UNKNOWN
    plan = ConnectionPlan(
        steps=steps,
        provider_name=provider.name_fa if provider.is_verified_fact else "",
        provider_is_verified_fact=provider.is_verified_fact,
        guide_lines=GENERIC_GUIDE,
        platform_error="" if targets.configured else "تنظیمات اتصال دامنه در سمت راستیسی کامل نیست؛ موضوع به تیم فنی اطلاع داده شد.",
    )
    if dd.INCORRECT_DELEGATION in codes:
        plan.name_server_note = ("Name Serverهای دامنه درست تنظیم نشده‌اند. این را نزد ثبت‌کننده دامنه بررسی کنید؛ "
                                 "تغییر Name Server فقط وقتی لازم است که DNS فعلی کار نکند، و قبل از آن باید رکوردهای ایمیل حفظ شوند.")
    return plan


def expected_value_for(domain: StoreDomain) -> str:
    return f"{VERIFICATION_VALUE_PREFIX}{domain.verification_token}" if domain.verification_token else ""
