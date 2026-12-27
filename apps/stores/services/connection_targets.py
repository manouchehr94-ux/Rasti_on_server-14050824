"""Central, validated custom-domain connection targets (D-03).

The only place that reads ``RASTISI_CUSTOM_DOMAIN_A_TARGETS``,
``..._AAAA_TARGETS`` and ``..._CNAME_TARGET``. Customer-facing DNS
instructions are generated from the result, never from a hard-coded IP.

An invalid entry is a *platform* configuration error: it is reported to
operators (``errors``) and makes ``configured`` False so customers see
"not available yet", never an instruction to fix RastiSi's own settings.
"""

import ipaddress
from dataclasses import dataclass

from django.conf import settings

from apps.stores.hostnames import normalize_hostname
from apps.stores.services import dns_simulation, dns_verification_mode
from django.core.exceptions import ValidationError


class PlatformConfigError(Exception):
    """RastiSi's own connection-target configuration is missing or invalid."""


@dataclass(frozen=True)
class ConnectionTargets:
    a_targets: tuple[str, ...]
    aaaa_targets: tuple[str, ...]
    cname_target: str
    errors: tuple[str, ...]
    warnings: tuple[str, ...]
    #: True ONLY in the simulated local preview, where no real target is configured: the address is a documentation address that stands in for
    #: the ingress and is never a real connection target. It is shown with ``dns_simulation.SIMULATED_TARGET_NOTE``.
    simulated: bool = False

    @property
    def configured(self) -> bool:
        return not self.errors and bool(self.a_targets or self.aaaa_targets or self.cname_target)

    def require(self) -> "ConnectionTargets":
        if not self.configured:
            raise PlatformConfigError("; ".join(self.errors) or "custom-domain connection targets are not configured")
        return self


def _never_valid(ip) -> str:
    if ip.is_loopback:
        return "loopback"
    if ip.is_unspecified:
        return "unspecified"
    if ip.is_multicast:
        return "multicast"
    if ip.is_link_local:
        return "link-local"
    if ip.is_reserved:
        return "reserved"
    return ""


def _parse_ips(values, version, setting_name):
    out, errors, warnings = [], [], []
    for raw in values:
        text = str(raw).strip()
        if not text:
            continue
        try:
            ip = ipaddress.ip_address(text)
        except ValueError:
            errors.append(f"{setting_name}: {text!r} is not an IP address")
            continue
        if ip.version != version:
            errors.append(f"{setting_name}: {text!r} is not an IPv{version} address")
            continue
        reason = _never_valid(ip)
        if reason:
            errors.append(f"{setting_name}: {text} is a {reason} address")
            continue
        if dns_simulation.is_documentation_address(text):
            warnings.append(f"{setting_name}: {text} is a documentation address (RFC 5737 / RFC 3849): it is never a real ingress, so no customer can reach the platform through it")
        elif not ip.is_global:
            warnings.append(f"{setting_name}: {text} is not a public address (acceptable only for staging)")
        if str(ip) not in out:
            out.append(str(ip))
    return tuple(out), errors, warnings


def load_connection_targets() -> ConnectionTargets:
    a, a_err, a_warn = _parse_ips(getattr(settings, "RASTISI_CUSTOM_DOMAIN_A_TARGETS", ()), 4, "RASTISI_CUSTOM_DOMAIN_A_TARGETS")
    aaaa, aaaa_err, aaaa_warn = _parse_ips(
        getattr(settings, "RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS", ()), 6, "RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS"
    )
    errors = a_err + aaaa_err
    cname = str(getattr(settings, "RASTISI_CUSTOM_DOMAIN_CNAME_TARGET", "") or "").strip().lower().rstrip(".")
    if cname:
        try:
            cname = normalize_hostname(cname)
        except ValidationError:
            errors.append(f"RASTISI_CUSTOM_DOMAIN_CNAME_TARGET: {cname!r} is not a valid hostname")
            cname = ""
    if dns_verification_mode.is_simulated() and not errors and not (a or aaaa or cname):
        # the local preview has no real ingress; the simulated one is labelled as such wherever it is shown
        return ConnectionTargets((dns_simulation.SIMULATED_A_TARGET,), (), "", (), ("simulated ingress address (preview only)",), simulated=True)
    return ConnectionTargets(a, aaaa, cname, tuple(errors), tuple(a_warn + aaaa_warn))
