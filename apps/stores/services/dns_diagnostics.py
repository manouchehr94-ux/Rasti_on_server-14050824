"""Provider-independent DNS discovery and accurate diagnostics (Phase 3, D-07 and D-08).

Pure logic over a ``DnsClient``: no Django, no sockets of its own. The production client (``dns_client.DnsPythonClient``)
sends DNS queries only; any address it is asked to contact directly (an authoritative name server taken from the customer's
own NS records) is first validated with ``netsafe.validate_address``, so a zone cannot aim RastiSi at an internal address.

``discover`` gathers what the public DNS says (recursive and per-authoritative-server). ``classify`` turns that evidence plus
what RastiSi expects into precise ``DnsIssue`` codes. A transient failure (timeout, SERVFAIL) is reported as such and is never
interpreted as "the customer lost ownership".
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from typing import Protocol

from apps.stores.services import dns_providers, netsafe

MAX_NAMESERVERS = 4
MAX_CNAME_DEPTH = 8

# --- issue codes -------------------------------------------------------------------------------------------------------
TXT_MISSING = "txt_missing"
TXT_WRONG_VALUE = "txt_wrong_value"
NXDOMAIN = "nxdomain"
SERVFAIL = "servfail"
REFUSED = "refused"
TIMEOUT = "timeout"
NO_AUTHORITATIVE = "no_authoritative_reachable"
INCORRECT_DELEGATION = "incorrect_delegation"
RESOLVER_INCONSISTENCY = "resolver_inconsistency"
PROPAGATION_PENDING = "propagation_pending"
A_INCORRECT = "a_incorrect"
AAAA_INCORRECT = "aaaa_incorrect"
CNAME_INCORRECT = "cname_incorrect"
CNAME_LOOP = "cname_loop"
CONFLICTING_RECORDS = "conflicting_records"
PROXY_UNVERIFIED = "proxy_unverified"
CAA_BLOCKS = "caa_blocks_issuance"
PLATFORM_CONFIG = "platform_config_error"
PROHIBITED_NAMESERVER = "prohibited_nameserver"

TRANSIENT = frozenset({SERVFAIL, REFUSED, TIMEOUT, NO_AUTHORITATIVE, PROPAGATION_PENDING, RESOLVER_INCONSISTENCY})

#: What a customer sees. Short, no jargon, no record syntax, no raw exception text.
CUSTOMER_MESSAGES = {
    TXT_MISSING: "رکورد تأیید مالکیت هنوز دیده نمی‌شود. اگر همین الان آن را اضافه کرده‌اید، چند دقیقه صبر کنید؛ ما خودکار بررسی می‌کنیم.",
    TXT_WRONG_VALUE: "رکوردی با نام درست پیدا شد اما مقدار آن با مقدار خواسته‌شده یکی نیست. لطفاً مقدار را دوباره کپی و جایگزین کنید.",
    NXDOMAIN: "این دامنه در اینترنت پیدا نشد. نام دامنه را بررسی کنید و مطمئن شوید ثبت و فعال است.",
    SERVFAIL: "سرویس DNS دامنه در این لحظه پاسخ درستی نمی‌دهد. معمولاً موقتی است و ما دوباره بررسی می‌کنیم.",
    REFUSED: "سرور DNS دامنه درخواست را نپذیرفت. اگر چند ساعت بعد همین پیام را دیدید، تنظیمات DNS دامنه را بررسی کنید.",
    TIMEOUT: "پاسخی از DNS دامنه نرسید. معمولاً موقتی است و ما دوباره بررسی می‌کنیم.",
    NO_AUTHORITATIVE: "هیچ‌کدام از سرورهای DNS دامنه در دسترس نبودند. ما دوباره تلاش می‌کنیم.",
    INCORRECT_DELEGATION: "سرورهای نام (Name Server) این دامنه به‌درستی تنظیم نشده‌اند. تنظیمات Name Server را نزد ثبت‌کننده دامنه بررسی کنید.",
    RESOLVER_INCONSISTENCY: "تغییر DNS هنوز همه‌جا پخش نشده است. نیازی به اقدام نیست؛ ما خودکار دوباره بررسی می‌کنیم.",
    PROPAGATION_PENDING: "تغییر شما ثبت شده و در حال پخش شدن است. نیازی به اقدام نیست؛ ما خودکار دوباره بررسی می‌کنیم.",
    A_INCORRECT: "رکورد آدرس (A) دامنه به سرور راستیسی اشاره نمی‌کند یا آدرس اضافی دارد. رکورد را مطابق راهنما اصلاح کنید.",
    AAAA_INCORRECT: "دامنه یک آدرس IPv6 (AAAA) دارد که به راستیسی اشاره نمی‌کند. این رکورد را حذف یا اصلاح کنید.",
    CNAME_INCORRECT: "رکورد CNAME دامنه به مقصد درست اشاره نمی‌کند. مقدار را مطابق راهنما اصلاح کنید.",
    CNAME_LOOP: "رکوردهای CNAME دامنه یکدیگر را دور می‌زنند. یکی از آن‌ها را اصلاح کنید.",
    CONFLICTING_RECORDS: "برای این نام چند رکورد ناسازگار وجود دارد. فقط یک نوع رکورد (A یا CNAME) باید باقی بماند.",
    PROXY_UNVERIFIED: "دامنه از سرویس واسط (مثل CDN) استفاده می‌کند و اتصال آن هنوز تأیید نشده است. حالت پروکسی را موقتاً خاموش کنید یا از پشتیبانی کمک بگیرید.",
    CAA_BLOCKS: "تنظیم CAA دامنه صدور گواهی امن را مسدود می‌کند. رکورد CAA را طوری تنظیم کنید که صدور توسط Let's Encrypt مجاز باشد، یا از پشتیبانی کمک بگیرید.",
    PLATFORM_CONFIG: "این بخش در حال حاضر از سمت راستیسی آماده نیست. موضوع به تیم فنی اطلاع داده شد؛ نیازی به اقدام شما نیست.",
    PROHIBITED_NAMESERVER: "یکی از سرورهای نام دامنه به نشانی نامعتبر اشاره می‌کند. تنظیمات Name Server را بررسی کنید.",
}


@dataclass(frozen=True)
class DnsAnswer:
    status: str  # ok | nodata | nxdomain | servfail | refused | timeout | error
    values: tuple = ()
    authoritative: bool = False
    ttl: int | None = None


class DnsClient(Protocol):
    def query(self, name: str, rtype: str, *, server: str | None = None) -> DnsAnswer: ...


@dataclass(frozen=True)
class DnsIssue:
    code: str
    severity: str  # error | warning | info
    detail: str = ""  # operator-only

    @property
    def customer_message(self) -> str:
        return CUSTOMER_MESSAGES.get(self.code, CUSTOMER_MESSAGES[SERVFAIL])

    @property
    def transient(self) -> bool:
        return self.code in TRANSIENT


@dataclass(frozen=True)
class ExpectedDns:
    verification_name: str = ""
    verification_value: str = ""
    a_targets: tuple = ()
    aaaa_targets: tuple = ()
    cname_target: str = ""
    targets_configured: bool = True
    accept_proxy_when_identity_ok: bool = False
    identity_ok: bool = False
    caa_issuer: str = "letsencrypt.org"


@dataclass
class DomainDiscovery:
    hostname: str
    zone: str = ""
    ns_names: tuple = ()
    rejected_nameservers: list = field(default_factory=list)
    reachable_servers: list = field(default_factory=list)
    lame_servers: list = field(default_factory=list)
    recursive: dict = field(default_factory=dict)       # rtype -> DnsAnswer for the hostname
    authoritative: dict = field(default_factory=dict)   # rtype -> {server: DnsAnswer}
    txt_recursive: DnsAnswer = DnsAnswer("nodata")
    txt_authoritative: dict = field(default_factory=dict)
    cname_chain: tuple = ()
    cname_loop: bool = False
    terminal: str = ""
    terminal_a: tuple = ()
    terminal_aaaa: tuple = ()
    caa: tuple = ()
    signed: bool = False
    provider: dns_providers.ProviderGuess = dns_providers.UNKNOWN


def _labels_up(hostname: str):
    labels = hostname.split(".")
    for i in range(len(labels) - 1):
        yield ".".join(labels[i:])


def discover(hostname: str, client: DnsClient, *, verification_name: str = "", policy: netsafe.ProbePolicy | None = None) -> DomainDiscovery:
    """Gather public DNS evidence for ``hostname``. Never raises for DNS problems; they become answer statuses."""
    policy = policy or netsafe.default_policy()
    d = DomainDiscovery(hostname=hostname)

    for candidate in _labels_up(hostname):
        answer = client.query(candidate, "NS")
        if answer.status == "ok" and answer.values:
            d.zone, d.ns_names = candidate, tuple(sorted({v.rstrip(".").lower() for v in answer.values}))
            break
        if answer.status in ("nxdomain",):
            d.recursive["NS"] = answer
        elif answer.status in ("servfail", "refused", "timeout", "error"):
            d.recursive["NS"] = answer
            break
    d.provider = dns_providers.identify(d.ns_names)

    addresses: dict = {}
    for name in d.ns_names[:MAX_NAMESERVERS]:
        found = []
        for rtype in ("A", "AAAA"):
            answer = client.query(name, rtype)
            for value in answer.values if answer.status == "ok" else ():
                try:
                    found.append(str(netsafe.validate_address(value, policy)))
                except netsafe.NetworkSafetyError as exc:
                    d.rejected_nameservers.append((name, exc.category))
        if found:
            addresses[name] = found[0]

    for rtype in ("A", "AAAA", "CNAME"):
        d.recursive[rtype] = client.query(hostname, rtype)
        d.authoritative[rtype] = {}
    if verification_name:
        d.txt_recursive = client.query(verification_name, "TXT")

    for name, address in addresses.items():
        soa = client.query(d.zone, "SOA", server=address)
        if soa.status != "ok" or not soa.authoritative:
            d.lame_servers.append((name, soa.status if soa.status != "ok" else "not_authoritative"))
            continue
        d.reachable_servers.append(name)
        for rtype in ("A", "AAAA", "CNAME"):
            d.authoritative[rtype][name] = client.query(hostname, rtype, server=address)
        if verification_name:
            d.txt_authoritative[name] = client.query(verification_name, "TXT", server=address)

    _follow_cname(d, client)
    d.caa = _find_caa(hostname, client)
    ds = client.query(d.zone, "DS") if d.zone else DnsAnswer("nodata")
    d.signed = ds.status == "ok" and bool(ds.values)
    return d


def _best(d: DomainDiscovery, rtype: str) -> DnsAnswer:
    """Prefer an authoritative answer; fall back to the recursive one."""
    for answer in d.authoritative.get(rtype, {}).values():
        if answer.status == "ok":
            return answer
    return d.recursive.get(rtype, DnsAnswer("nodata"))


def _follow_cname(d: DomainDiscovery, client: DnsClient) -> None:
    chain, seen, name = [], {d.hostname}, d.hostname
    answer = _best(d, "CNAME")
    for _ in range(MAX_CNAME_DEPTH):
        if answer.status != "ok" or not answer.values:
            break
        target = answer.values[0].rstrip(".").lower()
        chain.append(target)
        if target in seen:
            d.cname_loop = True
            break
        seen.add(target)
        name = target
        answer = client.query(name, "CNAME")
    d.cname_chain = tuple(chain)
    d.terminal = name
    for rtype, attr in (("A", "terminal_a"), ("AAAA", "terminal_aaaa")):
        result = _best(d, rtype) if name == d.hostname else client.query(name, rtype)
        setattr(d, attr, tuple(sorted(result.values)) if result.status == "ok" else ())


def _find_caa(hostname: str, client: DnsClient) -> tuple:
    for candidate in _labels_up(hostname):
        answer = client.query(candidate, "CAA")
        if answer.status == "ok" and answer.values:
            return tuple(answer.values)
    return ()


# --- classification ------------------------------------------------------------------------------------------------------
def caa_allows(values, issuer: str) -> bool:
    """RFC 8659: if any ``issue`` property exists, only the listed CAs may issue. No ``issue`` property = unrestricted."""
    issue_values = []
    for raw in values:
        parts = str(raw).split(None, 2)
        if len(parts) >= 2 and parts[1].lower() == "issue":
            value = parts[2].strip().strip('"') if len(parts) == 3 else ""
            issue_values.append(value.split(";")[0].strip().lower())
    if not issue_values:
        return True
    return issuer.lower() in issue_values


def _txt_values(answer: DnsAnswer):
    return tuple(answer.values) if answer.status == "ok" else ()


def classify(d: DomainDiscovery, expected: ExpectedDns) -> list[DnsIssue]:
    issues: list[DnsIssue] = []

    def add(code, severity="error", detail=""):
        if not any(i.code == code for i in issues):
            issues.append(DnsIssue(code, severity, detail))

    if not expected.targets_configured:
        add(PLATFORM_CONFIG, "error", "connection targets are not configured or invalid")

    for name, category in d.rejected_nameservers:
        add(PROHIBITED_NAMESERVER, "error", f"{name}: {category}")

    statuses = {a.status for a in d.recursive.values()}
    ns_status = d.recursive.get("NS")
    if not d.zone:
        if ns_status is not None and ns_status.status in ("nxdomain",):
            add(NXDOMAIN, "error", "no NS found for any parent of the hostname")
        elif ns_status is not None and ns_status.status in ("servfail", "refused", "timeout", "error"):
            add({"servfail": SERVFAIL, "refused": REFUSED, "timeout": TIMEOUT}.get(ns_status.status, SERVFAIL), "warning", "NS lookup failed")
        else:
            add(NXDOMAIN, "error", "no delegation found")
    elif {"nxdomain"} == statuses - {"nodata"} and "nxdomain" in statuses:
        add(NXDOMAIN, "error", "hostname does not exist in the zone")

    for status, code in (("servfail", SERVFAIL), ("refused", REFUSED), ("timeout", TIMEOUT)):
        if status in statuses and d.zone:
            add(code, "warning", f"recursive lookup returned {status}")

    if d.zone and d.ns_names and not d.reachable_servers:
        if d.lame_servers and all(reason in ("refused", "servfail", "not_authoritative") for _n, reason in d.lame_servers):
            add(INCORRECT_DELEGATION, "error", f"lame servers: {d.lame_servers}")
        else:
            add(NO_AUTHORITATIVE, "warning", f"unreachable: {d.lame_servers or d.rejected_nameservers}")
    elif d.lame_servers:
        add(INCORRECT_DELEGATION, "warning", f"some name servers are not authoritative: {d.lame_servers}")

    _classify_txt(d, expected, add)
    _classify_targets(d, expected, add)

    if d.caa and not caa_allows(d.caa, expected.caa_issuer):
        add(CAA_BLOCKS, "error", f"CAA {d.caa}")
    return issues


def _canon_ip_set(values) -> set[str]:
    out = set()
    for v in values:
        s = str(v).strip()
        if not s:
            continue
        try:
            out.add(ipaddress.ip_address(s).compressed)
        except ValueError:
            out.add(s.lower())
    return out


def _classify_txt(d, expected, add):
    if not expected.verification_name:
        return
    wanted = expected.verification_value
    if not wanted:
        return
    auth_values = [v for answer in d.txt_authoritative.values() for v in _txt_values(answer)]
    rec_values = list(_txt_values(d.txt_recursive))
    candidates = [v for v in (auth_values + rec_values) if v.strip().startswith("rastisi-verify=")]
    per_server_has = {
        srv: (wanted in (v.strip() for v in _txt_values(ans)))
        for srv, ans in d.txt_authoritative.items()
    }
    in_auth_any = any(per_server_has.values())
    in_auth_all = bool(per_server_has) and all(per_server_has.values())
    auth_disagree = len(per_server_has) >= 2 and in_auth_any and not in_auth_all
    in_rec = wanted in (v.strip() for v in rec_values)

    if auth_disagree:
        add(RESOLVER_INCONSISTENCY, "warning", "authoritative servers disagree on TXT verification record")
        return
    if in_auth_all and in_rec:
        return
    if in_auth_any and not in_rec:
        add(PROPAGATION_PENDING, "info", "TXT visible at authoritative servers, not yet via the recursive resolver")
    elif in_rec and not in_auth_any and d.reachable_servers:
        add(RESOLVER_INCONSISTENCY, "warning", "TXT visible via resolver but not at authoritative servers (stale cache?)")
    elif in_rec:
        return
    elif candidates:
        add(TXT_WRONG_VALUE, "error", "a rastisi-verify record exists with a different value")
    else:
        add(TXT_MISSING, "error", "no rastisi-verify TXT record")


def _classify_targets(d, expected, add):
    if not expected.targets_configured:
        return
    approved_a = _canon_ip_set(expected.a_targets)
    approved_aaaa = _canon_ip_set(expected.aaaa_targets)
    approved_cname = (expected.cname_target or "").strip().lower().rstrip(".")
    has_address_data = bool(d.terminal_a or d.terminal_aaaa or d.cname_chain)
    if not has_address_data:
        if not any(a.status in ("servfail", "refused", "timeout") for a in d.recursive.values()):
            add(A_INCORRECT, "error", "no A, AAAA or CNAME record for the hostname")
        return

    if d.cname_loop:
        add(CNAME_LOOP, "error", f"chain {d.cname_chain}")
        return
    a_here = _best(d, "A")
    if d.cname_chain and a_here.status == "ok" and a_here.values:
        add(CONFLICTING_RECORDS, "error", "CNAME and A at the same name")

    a_vals = _canon_ip_set(d.terminal_a)
    aaaa_vals = _canon_ip_set(d.terminal_aaaa)

    if d.cname_chain:
        reached = bool(approved_cname and approved_cname in d.cname_chain)
        terminal_a_ok = (not a_vals) or (bool(approved_a) and a_vals <= approved_a)
        terminal_aaaa_ok = (not aaaa_vals) or (bool(approved_aaaa) and aaaa_vals <= approved_aaaa)
        has_terminal_ips = bool(a_vals or aaaa_vals)
        if reached:
            # Validate terminal routing addresses when observed (a CNAME nominally hitting expected_cname
            # whose terminal addresses point elsewhere must not silently pass unless proxy+identity is verified).
            if not has_terminal_ips or (
                (not approved_a or terminal_a_ok) and (not approved_aaaa or terminal_aaaa_ok)
            ):
                return
            if _proxy_ok(d, expected):
                return
            add(
                PROXY_UNVERIFIED if _looks_proxied(d) else CNAME_INCORRECT,
                "error",
                f"chain {d.cname_chain} terminates at unexpected addresses A={sorted(a_vals)} AAAA={sorted(aaaa_vals)}",
            )
            return
        # CNAME that ends at an approved address set is also acceptable
        if has_terminal_ips and terminal_a_ok and terminal_aaaa_ok and ((a_vals and approved_a) or (aaaa_vals and approved_aaaa)):
            return
        if _proxy_ok(d, expected):
            return
        add(PROXY_UNVERIFIED if (a_vals or aaaa_vals) and not approved_cname else CNAME_INCORRECT, "error", f"chain {d.cname_chain} -> {sorted(a_vals)}")
        return

    a_ok = bool(a_vals) and bool(approved_a) and a_vals <= approved_a
    aaaa_ok = bool(aaaa_vals) and bool(approved_aaaa) and aaaa_vals <= approved_aaaa

    if approved_cname and not approved_a and not approved_aaaa and not a_ok and not aaaa_ok:
        add(CNAME_INCORRECT, "error", "approved target is a CNAME; hostname has address records instead")
        return
    # Valid IPv4 (with no unexpected IPv6) OR valid IPv6-only (with no unexpected IPv4)
    if (a_ok and (not aaaa_vals or aaaa_ok)) or (aaaa_ok and not a_vals):
        return
    if _proxy_ok(d, expected):
        return
    if a_vals and approved_a and a_vals & approved_a and not a_vals <= approved_a:
        add(CONFLICTING_RECORDS, "error", f"extra A records {sorted(a_vals - approved_a)}")
        return
    if aaaa_vals and approved_aaaa and aaaa_vals & approved_aaaa and not aaaa_vals <= approved_aaaa:
        add(CONFLICTING_RECORDS, "error", f"extra AAAA records {sorted(aaaa_vals - approved_aaaa)}")
        return
    if aaaa_vals and (not approved_aaaa or not aaaa_vals <= approved_aaaa) and (a_ok or not a_vals):
        add(AAAA_INCORRECT, "error", f"unexpected AAAA {sorted(aaaa_vals - approved_aaaa)}")
        return
    if a_vals and not a_ok:
        add(PROXY_UNVERIFIED if _looks_proxied(d) else A_INCORRECT, "error", f"A {sorted(a_vals)} not in the approved set")
        return
    add(A_INCORRECT, "error", "address records do not match the platform targets")


def _looks_proxied(d) -> bool:
    return d.provider.proxy_capable


def _proxy_ok(d, expected) -> bool:
    return bool(expected.accept_proxy_when_identity_ok and expected.identity_ok)


def blocking(issues) -> list[DnsIssue]:
    """Issues that prevent progress and are not just 'wait a little'."""
    return [i for i in issues if i.severity == "error" and not i.transient]
