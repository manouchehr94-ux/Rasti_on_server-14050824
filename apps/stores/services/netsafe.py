"""The one safe network-probe boundary for customer-controlled hostnames.

Every active probe of a customer's domain (HTTPS handshake, identity fetch,
ACME-route check) MUST go through this module. Nothing else in the code base
may call ``socket.create_connection`` / ``urllib`` / ``requests`` with a
hostname a merchant supplied.

Threat model: SSRF and DNS rebinding. A merchant controls the DNS of the
hostname they register, so they can point it at loopback, a private network,
a link-local/cloud-metadata address, or flip answers between a "safe" lookup
and the real connection.

Controls:

* The hostname is resolved **once** here. Every returned IPv4/IPv6 address
  must be globally routable and outside the explicit deny list; if any single
  address is prohibited the whole probe is refused (a mixed answer is not
  trusted).
* The socket is then opened to a **validated IP literal**, never to the name,
  so the OS cannot re-resolve to a different address between check and use
  (DNS-rebinding window closed).
* TLS keeps ``server_hostname=<hostname>``: SNI is sent and the certificate is
  verified against the *hostname*, not the IP.
* Only ports 80 and 443. Redirects are **not followed**; the ``Location`` is
  returned for classification. Timeouts, header and body sizes are bounded.
* Errors are reduced to a small set of categories with fixed customer-safe
  messages. The raw exception text (which can reveal internal addresses) is
  never returned; only the category is.

Tests that need loopback must build a ``ProbePolicy`` with
``extra_allowed_networks`` explicitly. There is deliberately no setting or
environment variable that relaxes the production policy.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import socket
import ssl
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable

ALLOWED_PORTS = frozenset({80, 443})
DEFAULT_TIMEOUT_SECONDS = 4.0
MAX_RESPONSE_BYTES = 64 * 1024
MAX_ADDRESSES = 16

# Belt and braces on top of ``ipaddress.is_global`` (whose answers differ
# between Python versions for a few special-use blocks).
_DENIED_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
        "172.16.0.0/12", "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15",
        "198.51.100.0/24", "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4", "255.255.255.255/32",
        "::/128", "::1/128", "::ffff:0:0/96", "64:ff9b::/96", "100::/64", "2001::/32",
        "2001:db8::/32", "2002::/16", "fc00::/7", "fe80::/10", "ff00::/8",
    )
)

CATEGORY_MESSAGES = {
    "invalid_host": "نام دامنه معتبر نیست.",
    "dns_failure": "نشانی دامنه در DNS پیدا نشد یا هنوز منتشر نشده است.",
    "prohibited_destination": "نشانی DNS این دامنه به مقصد غیرمجاز اشاره می‌کند.",
    "connect_failed": "اتصال به دامنه برقرار نشد.",
    "timeout": "پاسخی از دامنه در زمان مجاز دریافت نشد.",
    "tls_failed": "گواهی امن (SSL) دامنه هنوز معتبر یا آماده نیست.",
    "protocol_error": "پاسخ نامعتبر از دامنه دریافت شد.",
    "response_too_large": "پاسخ دامنه بیش از حد بزرگ بود.",
}


class NetworkSafetyError(Exception):
    """A probe was refused or failed. ``category`` is the only thing callers
    may show to customers (via ``public_message``); ``detail`` is for
    operators and logs and may name addresses."""

    def __init__(self, category: str, detail: str = ""):
        super().__init__(f"{category}: {detail}" if detail else category)
        self.category = category
        self.detail = detail

    @property
    def public_message(self) -> str:
        return CATEGORY_MESSAGES.get(self.category, CATEGORY_MESSAGES["connect_failed"])


Resolver = Callable[[str], Iterable[str]]


def system_resolver(hostname: str) -> list[str]:
    infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    out: list[str] = []
    for family, _t, _p, _c, sockaddr in infos:
        if family in (socket.AF_INET, socket.AF_INET6):
            address = sockaddr[0].split("%", 1)[0]
            if address not in out:
                out.append(address)
    return out


@dataclass(frozen=True)
class ProbePolicy:
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    max_response_bytes: int = MAX_RESPONSE_BYTES
    resolver: Resolver = system_resolver
    allowed_ports: frozenset = ALLOWED_PORTS
    #: Test-only escape hatch. Production code must never pass this.
    extra_allowed_networks: tuple = field(default_factory=tuple)
    #: Test-only: CA bundle used to verify the peer INSTEAD of the system store (e.g. a synthetic CA).
    ca_file: str | None = None
    #: ADDITIONAL trust anchor for an isolated STAGING deployment (the ACME staging CA's roots), loaded ON TOP of the system store. ``None``
    #: means «use RASTISI_PROBE_EXTRA_CA_FILE», which is empty unless the operator deliberately set it (see ``resolve_probe_extra_ca``).
    #: It never relaxes anything: hostname checking and certificate validation stay mandatory for every certificate.
    extra_ca_file: str | None = None


def default_policy() -> ProbePolicy:
    return ProbePolicy()


def validate_address(address: str, policy: ProbePolicy | None = None):
    """Return the parsed address if it is an acceptable public destination."""
    policy = policy or default_policy()
    try:
        ip = ipaddress.ip_address(str(address).strip().strip("[]"))
    except ValueError as exc:
        raise NetworkSafetyError("invalid_host", f"not an IP literal: {address!r}") from exc
    for allowed in policy.extra_allowed_networks:
        if ip in ipaddress.ip_network(allowed, strict=False):
            return ip
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        raise NetworkSafetyError("prohibited_destination", f"IPv4-mapped IPv6 {ip}")
    if any(ip in net for net in _DENIED_NETWORKS) or not ip.is_global:
        raise NetworkSafetyError("prohibited_destination", f"{ip} is not a public address")
    return ip


def resolve_public_addresses(hostname: str, policy: ProbePolicy | None = None) -> tuple[str, ...]:
    """Resolve ``hostname`` once and return only if **every** address is allowed."""
    policy = policy or default_policy()
    host = (hostname or "").strip().lower().rstrip(".")
    if not host or len(host) > 253:
        raise NetworkSafetyError("invalid_host", "empty or too long")
    # An IP literal is not an acceptable *domain*: it would skip DNS entirely.
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise NetworkSafetyError("invalid_host", "IP literal given as hostname")
    try:
        raw = list(policy.resolver(host))
    except socket.gaierror as exc:
        raise NetworkSafetyError("dns_failure", str(exc)) from exc
    except OSError as exc:
        raise NetworkSafetyError("dns_failure", str(exc)) from exc
    if not raw:
        raise NetworkSafetyError("dns_failure", "no addresses")
    if len(raw) > MAX_ADDRESSES:
        raise NetworkSafetyError("prohibited_destination", f"{len(raw)} addresses returned")
    return tuple(str(validate_address(a, policy)) for a in raw)


def _check_port(port: int, policy: ProbePolicy) -> None:
    if port not in policy.allowed_ports:
        raise NetworkSafetyError("invalid_host", f"port {port} not allowed")


def _connect_pinned(ip: str, port: int, timeout: float) -> socket.socket:
    return socket.create_connection((ip, port), timeout=timeout)


def _configured_extra_ca() -> str:
    try:
        from django.conf import settings

        return str(getattr(settings, "RASTISI_PROBE_EXTRA_CA_FILE", "") or "")
    except Exception:  # noqa: BLE001 - no Django configured (stand-alone use): no extra trust
        return ""


def _tls_context(policy: ProbePolicy) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=policy.ca_file) if policy.ca_file else ssl.create_default_context()
    extra = policy.extra_ca_file if policy.extra_ca_file is not None else _configured_extra_ca()
    if extra:
        context.load_verify_locations(cafile=extra)     # additive: the system roots stay trusted, nothing is turned off
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def _classify(exc: BaseException) -> NetworkSafetyError:
    if isinstance(exc, NetworkSafetyError):
        return exc
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return NetworkSafetyError("timeout", repr(exc))
    if isinstance(exc, ssl.SSLError) or isinstance(exc, ssl.CertificateError):
        return NetworkSafetyError("tls_failed", repr(exc))
    if isinstance(exc, (http.client.HTTPException, ValueError)):
        return NetworkSafetyError("protocol_error", repr(exc))
    if isinstance(exc, OSError):
        return NetworkSafetyError("connect_failed", repr(exc))
    return NetworkSafetyError("connect_failed", repr(exc))


@dataclass(frozen=True)
class TlsProbeResult:
    reachable: bool
    certificate_expires_at: datetime | None
    fingerprint_sha256: str
    address: str
    category: str  # "" on success
    detail: str

    @property
    def public_error(self) -> str:
        return "" if self.reachable else CATEGORY_MESSAGES.get(self.category, CATEGORY_MESSAGES["connect_failed"])


def _parse_not_after(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def probe_tls(hostname: str, policy: ProbePolicy | None = None, *, port: int = 443) -> TlsProbeResult:
    """Verified TLS handshake with ``hostname`` (SNI + hostname check), pinned to a validated IP."""
    policy = policy or default_policy()
    host = (hostname or "").strip().lower().rstrip(".")
    try:
        _check_port(port, policy)
        addresses = resolve_public_addresses(host, policy)
        last: NetworkSafetyError | None = None
        context = _tls_context(policy)
        for address in addresses:
            try:
                with _connect_pinned(address, port, policy.timeout) as raw:
                    raw.settimeout(policy.timeout)
                    with context.wrap_socket(raw, server_hostname=host) as tls:
                        cert = tls.getpeercert()
                        der = tls.getpeercert(binary_form=True)
                expires = _parse_not_after(cert.get("notAfter") if cert else None)
                fingerprint = hashlib.sha256(der).hexdigest() if der else ""
                return TlsProbeResult(True, expires, fingerprint, address, "", "")
            except BaseException as exc:  # noqa: BLE001 - classified below, never re-raised raw
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise
                last = _classify(exc)
        assert last is not None
        return TlsProbeResult(False, None, "", "", last.category, last.detail)
    except NetworkSafetyError as exc:
        return TlsProbeResult(False, None, "", "", exc.category, exc.detail)


@dataclass(frozen=True)
class HttpProbeResult:
    ok: bool
    status: int
    headers: dict
    body: bytes
    address: str
    category: str
    detail: str

    @property
    def is_redirect(self) -> bool:
        return 300 <= self.status < 400


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port, *, pinned_ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._pinned_ip = pinned_ip

    def connect(self):
        self.sock = _connect_pinned(self._pinned_ip, self.port, self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, *, pinned_ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._pinned_ip = pinned_ip
        self._tls_context = context

    def connect(self):
        raw = _connect_pinned(self._pinned_ip, self.port, self.timeout)
        self.sock = self._tls_context.wrap_socket(raw, server_hostname=self.host)


def http_get(
    hostname: str, path: str, policy: ProbePolicy | None = None, *, port: int = 443, tls: bool | None = None,
    extra_headers: dict | None = None,
) -> HttpProbeResult:
    """GET ``path`` from ``hostname`` over a pinned, validated address. Never follows redirects."""
    policy = policy or default_policy()
    host = (hostname or "").strip().lower().rstrip(".")
    if not path.startswith("/") or any(c in path for c in "\r\n \t"):
        return HttpProbeResult(False, 0, {}, b"", "", "invalid_host", "bad path")
    try:
        _check_port(port, policy)
        addresses = resolve_public_addresses(host, policy)
    except NetworkSafetyError as exc:
        return HttpProbeResult(False, 0, {}, b"", "", exc.category, exc.detail)

    use_tls = (port != 80) if tls is None else tls
    last: NetworkSafetyError | None = None
    for address in addresses:
        conn = None
        try:
            if use_tls:
                conn = _PinnedHTTPSConnection(host, port, pinned_ip=address, timeout=policy.timeout, context=_tls_context(policy))
            else:
                conn = _PinnedHTTPConnection(host, port, pinned_ip=address, timeout=policy.timeout)
            headers = {"User-Agent": "RastiSi-DomainCheck/1", "Accept": "*/*", "Connection": "close"}
            headers.update(extra_headers or {})
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read(policy.max_response_bytes + 1)
            if len(body) > policy.max_response_bytes:
                raise NetworkSafetyError("response_too_large", f"> {policy.max_response_bytes}")
            hdrs = {k.lower(): v[:512] for k, v in list(response.getheaders())[:50]}
            return HttpProbeResult(True, response.status, hdrs, body, address, "", "")
        except BaseException as exc:  # noqa: BLE001
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            last = _classify(exc)
        finally:
            if conn is not None:
                conn.close()
    assert last is not None
    return HttpProbeResult(False, 0, {}, b"", "", last.category, last.detail)
