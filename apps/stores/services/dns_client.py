"""dnspython implementation of ``dns_diagnostics.DnsClient``.

Two kinds of query, both DNS-only (no TCP/HTTP towards customer hosts):

* recursive, through the system resolver configuration;
* direct to one authoritative server taken from the zone's own NS records. The target address is re-validated here with
  ``netsafe.validate_address`` even though discovery already did, so this class can never be pointed at an internal address.

Only answer sections whose owner name equals the queried name are used, so a recursive resolver that followed a CNAME cannot make
the target's addresses look like the hostname's own records.
"""

import dns.exception
import dns.flags
import dns.message
import dns.name
import dns.query
import dns.rcode
import dns.rdatatype
import dns.resolver

from apps.stores.services import netsafe
from apps.stores.services.dns_diagnostics import DnsAnswer

_RCODES = {"NXDOMAIN": "nxdomain", "SERVFAIL": "servfail", "REFUSED": "refused"}


def _values(rrset, rtype: str) -> tuple:
    out = []
    for rdata in rrset:
        if rtype == "TXT":
            out.append(b"".join(rdata.strings).decode("utf-8", errors="replace"))
        elif rtype in ("CNAME", "NS"):
            out.append(rdata.target.to_text().rstrip(".").lower())
        elif rtype == "CAA":
            out.append(f'{rdata.flags} {rdata.tag.decode("ascii", errors="replace")} "{rdata.value.decode("utf-8", errors="replace")}"')
        else:
            out.append(rdata.to_text())
    return tuple(sorted(set(out)))


class SimulatedDnsMode(RuntimeError):
    """The process runs the simulated preview: no real DNS client may exist, so no real query can ever be made from it."""


class DnsPythonClient:
    def __init__(self, timeout: float = 3.0):
        from apps.stores.services import dns_verification_mode

        if dns_verification_mode.is_simulated():
            raise SimulatedDnsMode("RASTISI_DNS_VERIFICATION_MODE=simulated: the real DNS client is disabled in the local preview")
        self.timeout = timeout

    def query(self, name: str, rtype: str, *, server: str | None = None) -> DnsAnswer:
        try:
            qname = dns.name.from_text(name)
        except (dns.exception.DNSException, UnicodeError):
            return DnsAnswer("error")
        if server is not None:
            return self._direct(qname, rtype, server)
        return self._recursive(qname, rtype)

    def _recursive(self, qname, rtype: str) -> DnsAnswer:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = resolver.timeout = self.timeout
        try:
            answer = resolver.resolve(qname, rtype, raise_on_no_answer=False)
        except dns.resolver.NXDOMAIN:
            return DnsAnswer("nxdomain")
        except dns.resolver.NoNameservers:
            return DnsAnswer("servfail")
        except dns.exception.Timeout:
            return DnsAnswer("timeout")
        except (dns.exception.DNSException, OSError):
            return DnsAnswer("error")
        rrset = answer.rrset
        if rrset is None or (rtype != "CNAME" and rrset.name != qname):
            return DnsAnswer("nodata")
        return DnsAnswer("ok", _values(rrset, rtype), authoritative=False, ttl=rrset.ttl)

    def _direct(self, qname, rtype: str, server: str) -> DnsAnswer:
        try:
            address = str(netsafe.validate_address(server))
        except netsafe.NetworkSafetyError:
            return DnsAnswer("error")
        request = dns.message.make_query(qname, rtype)
        try:
            response = dns.query.udp(request, address, timeout=self.timeout)
            if response.flags & dns.flags.TC:
                response = dns.query.tcp(request, address, timeout=self.timeout)
        except dns.exception.Timeout:
            return DnsAnswer("timeout")
        except (dns.exception.DNSException, OSError):
            return DnsAnswer("error")
        status = _RCODES.get(dns.rcode.to_text(response.rcode()))
        if status:
            return DnsAnswer(status)
        authoritative = bool(response.flags & dns.flags.AA)
        for rrset in response.answer:
            if rrset.name == qname and dns.rdatatype.to_text(rrset.rdtype) == rtype:
                return DnsAnswer("ok", _values(rrset, rtype), authoritative=authoritative, ttl=rrset.ttl)
        # SOA is answered in the authority section by a server that is authoritative but has no data
        return DnsAnswer("nodata", (), authoritative=authoritative)
