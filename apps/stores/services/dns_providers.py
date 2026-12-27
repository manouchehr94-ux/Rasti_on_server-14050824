"""Extensible DNS-provider identification from authoritative name-server evidence (Phase 3.3).

Rules:
* A provider is only ever named from the **authoritative NS records** of the zone, never from the registrar and never from
  the address a hostname points at. Registrar, authoritative DNS, hosting and CDN are four different questions.
* Every signature carries its evidence. ``HIGH`` is used only for a pattern verified against the provider's own
  documentation (URL and review date recorded). ``MEDIUM`` marks a well-known pattern that has not been re-verified here;
  the UI must phrase it as "appears to be", never as fact. Nothing matched means ``NONE`` (unknown).
* Detection says nothing about API availability, commercial cooperation or a guide. ``support_level`` is the honest current
  integration status and stays ``generic`` until a verified guide/adapter exists (Phases 4 and 7).
* Every signature states the KIND of its evidence: ``vendor_documentation`` (only then may the confidence be HIGH),
  ``third_party_observation`` (the name servers were observed serving several unrelated domains in public lookup aggregators:
  MEDIUM at best), ``owner_report`` (named in the project owner's historical report only: LOW). A LOW or MEDIUM detection is a
  hint for staff and is phrased as "appears to be"; the customer UI never presents it as fact.
* Iranian providers without any evidence (IranServer, MihanWebHost, ...) stay in ``PENDING_EVIDENCE``: no signature is shipped for
  them until their real name servers are captured from DNS evidence. They are reported as unknown, never guessed.
"""

import re
from dataclasses import dataclass

HIGH = "high"
MEDIUM = "medium"
LOW = "low"
NONE = "none"
_RANK = {NONE: 0, LOW: 1, MEDIUM: 2, HIGH: 3}

VENDOR_DOCUMENTATION = "vendor_documentation"
THIRD_PARTY_OBSERVATION = "third_party_observation"
OWNER_REPORT = "owner_report"

GENERIC = "generic"          # no provider-specific guide or integration

PENDING_EVIDENCE = ("iranserver", "mihanwebhost")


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
    evidence_kind: str = ""
    low_patterns: tuple = ()  # names reported by the owner only: they lower the whole detection to LOW

    def matches(self, ns_name: str) -> bool:
        return any(re.fullmatch(pattern, ns_name) for pattern in (*self.ns_patterns, *self.low_patterns))

    def confidence_for(self, ns_name: str) -> str:
        if any(re.fullmatch(pattern, ns_name) for pattern in self.low_patterns):
            return LOW
        return self.confidence


SIGNATURES = (
    ProviderSignature(
        "cloudflare", "Cloudflare", "کلودفلر", (r"[a-z0-9-]+\.ns\.cloudflare\.com",), HIGH,
        "https://developers.cloudflare.com/dns/nameservers/", "2026-12-09", proxy_capable=True, evidence_kind=VENDOR_DOCUMENTATION,
    ),
    # ParsPack: ns1..ns4.parspack.co were observed as the authoritative name servers of several unrelated domains in public lookup
    # aggregators (checked 2026-12-09), which also label those domains "ParsPack cloud Hosting Services". That is observation, not
    # vendor documentation, so MEDIUM at most. rock/tundra.parspack.net come from the project owner's historical report only: no
    # independent public evidence was found, so they lower the detection to LOW. No ParsPack guide or API support is claimed.
    ProviderSignature(
        "parspack", "ParsPack", "پارس‌پک", (r"ns[1-4]\.parspack\.co",), MEDIUM,
        "https://website.informer.com/cotton-candy.ir", "2026-12-09", evidence_kind=THIRD_PARTY_OBSERVATION,
        low_patterns=(r"(?:rock|tundra)\.parspack\.net",),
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
    evidence_kind: str = ""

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
    confidence = min((signature.confidence_for(n) for n in hits), key=_RANK.__getitem__)
    if unmatched and confidence == HIGH:
        confidence = MEDIUM  # part of the zone is delegated elsewhere: not a clean single-provider fact
    kind = OWNER_REPORT if confidence == LOW else signature.evidence_kind
    return ProviderGuess(
        signature.code, signature.name, signature.name_fa, confidence, tuple(hits), signature.evidence_url,
        signature.reviewed_on, signature.support_level, signature.proxy_capable, evidence_kind=kind,
    )
