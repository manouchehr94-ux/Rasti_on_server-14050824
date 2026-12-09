"""Extensible DNS-provider identification from authoritative name-server evidence (Phase 3.3).

Rules:
* A provider is only ever named from the **authoritative NS records** of the zone, never from the registrar and never from
  the address a hostname points at. Registrar, authoritative DNS, hosting and CDN are four different questions.
* Every signature carries its evidence. ``HIGH`` is used only for a pattern verified against the provider's own
  documentation (URL and review date recorded). ``MEDIUM`` marks a well-known pattern that has not been re-verified here;
  the UI must phrase it as "appears to be", never as fact. Nothing matched means ``NONE`` (unknown).
* Detection says nothing about API availability, commercial cooperation or a guide. ``support_level`` is the honest current
  integration status and stays ``generic`` until a verified guide/adapter exists (Phases 4 and 7).
* Iranian providers (ParsPack, IranServer, MihanWebHost, ...) are listed in ``PENDING_EVIDENCE``: no signature is shipped for
  them until their real name servers are captured from DNS evidence. They are therefore reported as unknown, never guessed.
"""

import re
from dataclasses import dataclass

HIGH = "high"
MEDIUM = "medium"
NONE = "none"

GENERIC = "generic"          # no provider-specific guide or integration

PENDING_EVIDENCE = ("parspack", "iranserver", "mihanwebhost")


@dataclass(frozen=True)
class ProviderSignature:
    code: str
    name: str
    name_fa: str
    ns_patterns: tuple
    confidence: str
    evidence_url: str = ""
    reviewed_on: str = ""
    support_level: str = GENERIC
    proxy_capable: bool = False

    def matches(self, ns_name: str) -> bool:
        return any(re.fullmatch(pattern, ns_name) for pattern in self.ns_patterns)


SIGNATURES = (
    ProviderSignature(
        "cloudflare", "Cloudflare", "کلودفلر", (r"[a-z0-9-]+\.ns\.cloudflare\.com",), HIGH,
        "https://developers.cloudflare.com/dns/nameservers/", "2026-12-09", proxy_capable=True,
    ),
    ProviderSignature("aws_route53", "Amazon Route 53", "آمازون Route 53", (r"ns-\d+\.awsdns-\d+\.(?:com|net|org|co\.uk)",), MEDIUM),
    ProviderSignature("google_cloud_dns", "Google Cloud DNS", "گوگل Cloud DNS", (r"ns-cloud-[a-e]\d\.googledomains\.com",), MEDIUM),
    ProviderSignature("azure_dns", "Azure DNS", "Azure DNS", (r"ns\d-\d+\.azure-dns\.(?:com|net|org|info)",), MEDIUM),
    ProviderSignature("godaddy", "GoDaddy", "گودَدی", (r"ns\d+\.domaincontrol\.com",), MEDIUM),
    ProviderSignature("namecheap", "Namecheap", "نیم‌چیپ", (r"dns\d\.registrar-servers\.com",), MEDIUM),
    ProviderSignature("digitalocean", "DigitalOcean", "دیجیتال‌اوشن", (r"ns[123]\.digitalocean\.com",), MEDIUM),
)


@dataclass(frozen=True)
class ProviderGuess:
    code: str
    name: str
    name_fa: str
    confidence: str
    matched_ns: tuple
    evidence_url: str
    reviewed_on: str
    support_level: str
    proxy_capable: bool
    mixed: bool = False

    @property
    def is_verified_fact(self) -> bool:
        """Only HIGH-confidence, single-provider detections may be shown as fact."""
        return self.confidence == HIGH and not self.mixed


UNKNOWN = ProviderGuess("", "", "", NONE, (), "", "", GENERIC, False)


def identify(ns_names) -> ProviderGuess:
    """Identify the authoritative DNS provider from NS host names. Unknown when nothing, or several providers, match."""
    names = sorted({str(n).strip().lower().rstrip(".") for n in ns_names if n})
    if not names:
        return UNKNOWN
    matched: dict = {}
    for name in names:
        for signature in SIGNATURES:
            if signature.matches(name):
                matched.setdefault(signature.code, (signature, []))[1].append(name)
    if not matched:
        return UNKNOWN
    if len(matched) > 1:
        return ProviderGuess("", "", "", NONE, tuple(names), "", "", GENERIC, False, mixed=True)
    signature, hits = next(iter(matched.values()))
    unmatched = [n for n in names if n not in hits]
    confidence = signature.confidence if not unmatched else MEDIUM if signature.confidence == HIGH else signature.confidence
    return ProviderGuess(
        signature.code, signature.name, signature.name_fa, confidence, tuple(hits), signature.evidence_url,
        signature.reviewed_on, signature.support_level, signature.proxy_capable,
    )
