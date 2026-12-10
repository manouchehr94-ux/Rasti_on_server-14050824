"""Phase 3: provider identification and accurate DNS classification (D-07, D-08). Standard library only; no real DNS."""

import unittest

from apps.stores.services import dns_diagnostics as dd
from apps.stores.services import dns_providers as providers
from apps.stores.services.dns_diagnostics import DnsAnswer, ExpectedDns

HOST = "shop.example.com"
VNAME = "_rastisi-verify.shop.example.com"
TOKEN = "rastisi-verify=abc123"
OURS = "203.0.113.10"
OURS6 = "2001:db8::10"
NS1, NS2 = "ns1.dnshost.example", "ns2.dnshost.example"
NS_IP = {NS1: "93.184.216.1", NS2: "93.184.216.2"}


def ok(*values, aa=False):
    return DnsAnswer("ok", tuple(values), authoritative=aa)


class FakeClient:
    def __init__(self):
        self.table = {}
        self.calls = []

    def set(self, name, rtype, answer, server=None):
        self.table[(name, rtype, server)] = answer
        return self

    def query(self, name, rtype, *, server=None):
        self.calls.append((name, rtype, server))
        return self.table.get((name, rtype, server), DnsAnswer("nodata"))


def zone(client, *, ns=(NS1, NS2), a=(OURS,), aaaa=(), cname=None, txt=(TOKEN,), txt_auth=None, soa_ok=True, rec_txt=True):
    """A healthy zone: delegation, reachable authoritative servers, records at both authoritative servers and the resolver."""
    client.set("example.com", "NS", ok(*ns))
    for n in ns:
        client.set(n, "A", ok(NS_IP.get(n, "93.184.216.9")))
        address = NS_IP.get(n, "93.184.216.9")
        if soa_ok:
            client.set("example.com", "SOA", ok("ns hostmaster 1 2 3 4 5", aa=True), server=address)
        for rtype, vals in (("A", a), ("AAAA", aaaa), ("CNAME", (cname,) if cname else ())):
            if vals:
                client.set(HOST, rtype, ok(*vals, aa=True), server=address)
        tv = txt if txt_auth is None else txt_auth
        if tv:
            client.set(VNAME, "TXT", ok(*tv, aa=True), server=address)
    for rtype, vals in (("A", a), ("AAAA", aaaa), ("CNAME", (cname,) if cname else ())):
        if vals:
            client.set(HOST, rtype, ok(*vals))
    if txt and rec_txt:
        client.set(VNAME, "TXT", ok(*txt))
    return client


def expected(**kw):
    base = dict(verification_name=VNAME, verification_value=TOKEN, a_targets=(OURS,), cname_target="edge.rastisi.test")
    base.update(kw)
    return ExpectedDns(**base)


def codes(client, **kw):
    d = dd.discover(HOST, client, verification_name=VNAME)
    return [i.code for i in dd.classify(d, expected(**kw))], d


class HealthyAndTxtTests(unittest.TestCase):
    def test_healthy_zone_has_no_issues(self):
        found, d = codes(zone(FakeClient()))
        self.assertEqual(found, [])
        self.assertEqual(d.zone, "example.com")
        self.assertEqual(sorted(d.reachable_servers), [NS1, NS2])

    def test_txt_missing_wrong_value_and_correct(self):
        self.assertEqual(codes(zone(FakeClient(), txt=()))[0], [dd.TXT_MISSING])
        self.assertEqual(codes(zone(FakeClient(), txt=("rastisi-verify=OTHER",)))[0], [dd.TXT_WRONG_VALUE])
        self.assertEqual(codes(zone(FakeClient(), txt=("unrelated=1",)))[0], [dd.TXT_MISSING])
        self.assertEqual(codes(zone(FakeClient()))[0], [])

    def test_txt_visible_only_at_authoritative_servers_is_pending_not_missing(self):
        client = zone(FakeClient(), rec_txt=False)
        found, _ = codes(client)
        self.assertEqual(found, [dd.PROPAGATION_PENDING])
        self.assertTrue(dd.DnsIssue(dd.PROPAGATION_PENDING, "info").transient)

    def test_txt_visible_only_via_resolver_is_an_inconsistency_not_success(self):
        client = zone(FakeClient(), txt_auth=("rastisi-verify=OLD",))
        client.set(VNAME, "TXT", ok(TOKEN))
        self.assertEqual(codes(client)[0], [dd.RESOLVER_INCONSISTENCY])


class FailureClassificationTests(unittest.TestCase):
    def test_nxdomain_when_nothing_delegates_the_name(self):
        client = FakeClient().set("example.com", "NS", DnsAnswer("nxdomain")).set("com", "NS", DnsAnswer("nxdomain"))
        self.assertEqual(codes(client)[0][0], dd.NXDOMAIN)

    def test_hostname_nxdomain_inside_a_live_zone(self):
        client = zone(FakeClient(), a=(), txt=())
        for rtype in ("A", "AAAA", "CNAME"):
            client.set(HOST, rtype, DnsAnswer("nxdomain"))
        self.assertIn(dd.NXDOMAIN, codes(client)[0])

    def test_resolver_failures_are_transient_and_distinct(self):
        for status, code in (("servfail", dd.SERVFAIL), ("refused", dd.REFUSED), ("timeout", dd.TIMEOUT)):
            with self.subTest(status):
                client = zone(FakeClient(), a=(), txt=())
                for rtype in ("A", "AAAA", "CNAME"):
                    client.set(HOST, rtype, DnsAnswer(status))
                found, d = codes(client)
                self.assertIn(code, found)
                issues = dd.classify(d, expected())
                self.assertFalse([i for i in dd.blocking(issues) if i.code == code], "a lookup failure is never a blocking customer error")
                self.assertNotIn(dd.A_INCORRECT, found)

    def test_ns_lookup_timeout_is_reported_as_timeout_not_nxdomain(self):
        client = FakeClient().set("example.com", "NS", DnsAnswer("timeout"))
        self.assertIn(dd.TIMEOUT, codes(client)[0])
        self.assertNotIn(dd.NXDOMAIN, codes(client)[0])

    def test_lame_delegation_when_every_server_refuses(self):
        client = zone(FakeClient())
        for n in (NS1, NS2):
            client.set("example.com", "SOA", DnsAnswer("refused"), server=NS_IP[n])
        found, d = codes(client)
        self.assertIn(dd.INCORRECT_DELEGATION, found)
        self.assertEqual(d.reachable_servers, [])

    def test_servers_that_answer_without_authority_are_lame(self):
        client = zone(FakeClient())
        for n in (NS1, NS2):
            client.set("example.com", "SOA", ok("x", aa=False), server=NS_IP[n])
        self.assertIn(dd.INCORRECT_DELEGATION, codes(client)[0])

    def test_unreachable_authoritative_servers_are_transient(self):
        client = zone(FakeClient())
        for n in (NS1, NS2):
            client.set("example.com", "SOA", DnsAnswer("timeout"), server=NS_IP[n])
        found, d = codes(client)
        self.assertIn(dd.NO_AUTHORITATIVE, found)
        self.assertNotIn(dd.INCORRECT_DELEGATION, found)
        self.assertTrue(all(i.transient for i in dd.classify(d, expected()) if i.code == dd.NO_AUTHORITATIVE))

    def test_one_lame_server_is_only_a_warning(self):
        client = zone(FakeClient())
        client.set("example.com", "SOA", DnsAnswer("refused"), server=NS_IP[NS2])
        issues = dd.classify(dd.discover(HOST, client, verification_name=VNAME), expected())
        lame = [i for i in issues if i.code == dd.INCORRECT_DELEGATION]
        self.assertEqual([i.severity for i in lame], ["warning"])

    def test_name_server_pointing_inside_the_network_is_never_queried(self):
        client = zone(FakeClient())
        client.set(NS1, "A", ok("10.0.0.7"))
        client.set(NS2, "A", ok("169.254.169.254"))
        found, d = codes(client)
        self.assertIn(dd.PROHIBITED_NAMESERVER, found)
        self.assertEqual([c for c in client.calls if c[2] is not None], [])
        self.assertEqual(sorted(n for n, _ in d.rejected_nameservers), [NS1, NS2])

    def test_platform_misconfiguration_is_its_own_code(self):
        found, _ = codes(zone(FakeClient()), targets_configured=False)
        self.assertIn(dd.PLATFORM_CONFIG, found)


class TargetVerificationTests(unittest.TestCase):
    def test_a_record_must_be_ours_and_nothing_else(self):
        self.assertEqual(codes(zone(FakeClient(), a=("192.0.2.77",)))[0], [dd.A_INCORRECT])
        self.assertEqual(codes(zone(FakeClient(), a=(OURS, "192.0.2.77")))[0], [dd.CONFLICTING_RECORDS])
        self.assertEqual(codes(zone(FakeClient(), a=()))[0], [dd.A_INCORRECT])

    def test_unexpected_ipv6_is_detected_even_when_ipv4_is_correct(self):
        found, _ = codes(zone(FakeClient(), aaaa=("2001:db8:ffff::1",)))
        self.assertEqual(found, [dd.AAAA_INCORRECT])

    def test_ipv6_is_accepted_only_when_it_is_an_approved_target(self):
        self.assertEqual(codes(zone(FakeClient(), aaaa=(OURS6,)), aaaa_targets=(OURS6,))[0], [])
        self.assertEqual(codes(zone(FakeClient(), aaaa=("2001:db8::99",)), aaaa_targets=(OURS6,))[0], [dd.AAAA_INCORRECT])

    def test_cname_to_the_approved_target(self):
        client = zone(FakeClient(), a=(), cname="edge.rastisi.test")
        self.assertEqual(codes(client)[0], [])

    def test_cname_chain_through_another_name_still_reaches_the_target(self):
        client = zone(FakeClient(), a=(), cname="alias.other.example")
        client.set("alias.other.example", "CNAME", ok("edge.rastisi.test"))
        self.assertEqual(codes(client)[0], [])

    def test_cname_to_the_wrong_place_and_loops(self):
        client = zone(FakeClient(), a=(), cname="elsewhere.example.net")
        client.set("elsewhere.example.net", "A", ok("192.0.2.1"))
        self.assertEqual(codes(client)[0], [dd.CNAME_INCORRECT])
        loop = zone(FakeClient(), a=(), cname="b.example.net")
        loop.set("b.example.net", "CNAME", ok(HOST))
        self.assertEqual(codes(loop)[0], [dd.CNAME_LOOP])

    def test_cname_and_a_at_the_same_name_conflict(self):
        client = zone(FakeClient(), a=(OURS,), cname="edge.rastisi.test")
        self.assertIn(dd.CONFLICTING_RECORDS, codes(client)[0])

    def test_proxy_in_front_is_not_accepted_without_verified_identity(self):
        client = zone(FakeClient(), ns=("ada.ns.cloudflare.com", "bob.ns.cloudflare.com"), a=("104.16.0.1",))
        found, d = codes(client)
        self.assertEqual(found, [dd.PROXY_UNVERIFIED])
        self.assertEqual(d.provider.code, "cloudflare")
        self.assertEqual(codes(client, accept_proxy_when_identity_ok=True)[0], [dd.PROXY_UNVERIFIED])
        self.assertEqual(codes(client, accept_proxy_when_identity_ok=True, identity_ok=True)[0], [])
        self.assertEqual(codes(client, identity_ok=True)[0], [dd.PROXY_UNVERIFIED])  # proxy mode itself is off unless enabled

    def test_unproxied_foreign_address_on_an_unknown_provider_is_a_plain_a_error(self):
        self.assertEqual(codes(zone(FakeClient(), a=("192.0.2.1",)))[0], [dd.A_INCORRECT])


class CaaTests(unittest.TestCase):
    def test_caa_rules(self):
        self.assertTrue(dd.caa_allows([], "letsencrypt.org"))
        self.assertTrue(dd.caa_allows(['0 issue "letsencrypt.org"'], "letsencrypt.org"))
        self.assertTrue(dd.caa_allows(['0 issue "digicert.com"', '0 issue "letsencrypt.org; validationmethods=http-01"'], "letsencrypt.org"))
        self.assertFalse(dd.caa_allows(['0 issue "digicert.com"'], "letsencrypt.org"))
        self.assertFalse(dd.caa_allows(['0 issue ";"'], "letsencrypt.org"))
        self.assertTrue(dd.caa_allows(['0 iodef "mailto:a@b.c"', '0 issuewild "digicert.com"'], "letsencrypt.org"))

    def test_blocking_caa_is_reported_with_a_customer_message(self):
        client = zone(FakeClient())
        client.set("shop.example.com", "CAA", ok('0 issue "digicert.com"'))
        found, d = codes(client)
        self.assertEqual(found, [dd.CAA_BLOCKS])
        self.assertIn("CAA", dd.classify(d, expected())[0].customer_message)

    def test_caa_is_found_on_a_parent_name(self):
        client = zone(FakeClient())
        client.set("example.com", "CAA", ok('0 issue "letsencrypt.org"'))
        self.assertEqual(codes(client)[0], [])


class ProviderRegistryTests(unittest.TestCase):
    def test_cloudflare_is_verified_fact_only_when_every_ns_matches(self):
        guess = providers.identify(["ada.ns.cloudflare.com.", "BOB.NS.CLOUDFLARE.COM"])
        self.assertEqual((guess.code, guess.confidence, guess.is_verified_fact), ("cloudflare", providers.HIGH, True))
        self.assertTrue(guess.evidence_url.startswith("https://developers.cloudflare.com/"))
        partial = providers.identify(["ada.ns.cloudflare.com", "ns1.somewhere-else.example"])
        self.assertEqual((partial.code, partial.confidence, partial.is_verified_fact), ("cloudflare", providers.MEDIUM, False))

    def test_medium_patterns_are_never_a_verified_fact(self):
        for ns, code in (("ns-123.awsdns-45.com", "aws_route53"), ("ns12.domaincontrol.com", "godaddy"), ("dns1.registrar-servers.com", "namecheap")):
            with self.subTest(ns):
                guess = providers.identify([ns])
                self.assertEqual((guess.code, guess.confidence, guess.is_verified_fact), (code, providers.MEDIUM, False))

    def test_unknown_mixed_and_vanity_name_servers_are_unknown(self):
        self.assertEqual(providers.identify(["ns1.shop-owner.example", "ns2.shop-owner.example"]).confidence, providers.NONE)
        self.assertEqual(providers.identify([]).code, "")
        mixed = providers.identify(["ada.ns.cloudflare.com", "ns-1.awsdns-1.com"])
        self.assertEqual((mixed.code, mixed.confidence, mixed.mixed, mixed.is_verified_fact), ("", providers.NONE, True, False))

    def test_parspack_is_graded_by_the_kind_of_evidence_and_never_a_fact(self):
        observed = providers.identify(["ns1.parspack.co", "NS2.parspack.co.", "ns3.parspack.co", "ns4.parspack.co"])
        self.assertEqual((observed.code, observed.confidence, observed.is_verified_fact), ("parspack", providers.MEDIUM, False))
        self.assertEqual(observed.evidence_kind, providers.THIRD_PARTY_OBSERVATION)
        reported = providers.identify(["rock.parspack.net", "tundra.parspack.net"])  # owner's historical report only
        self.assertEqual((reported.code, reported.confidence, reported.is_verified_fact), ("parspack", providers.LOW, False))
        self.assertEqual(reported.evidence_kind, providers.OWNER_REPORT)
        mixed_evidence = providers.identify(["ns1.parspack.co", "rock.parspack.net"])
        self.assertEqual(mixed_evidence.confidence, providers.LOW)  # the weakest evidence in the set decides
        self.assertEqual(providers.identify(["ns1.parspack.co", "ns-1.awsdns-1.com"]).mixed, True)
        self.assertEqual(providers.SIGNATURES[0].evidence_kind, providers.VENDOR_DOCUMENTATION)

    def test_lookalike_names_and_unevidenced_iranian_providers_are_not_guessed(self):
        for ns in ("ns1.parspack.net", "ns5.parspack.co", "ns1.parspack.co.evil.example", "evilns1.parspack.co", "ns1.iranserver.com", "ns1.mihanwebhost.com"):
            self.assertEqual(providers.identify([ns]).code, "", ns)
        self.assertEqual(set(providers.PENDING_EVIDENCE), {"iranserver", "mihanwebhost"})
        self.assertFalse({s.code for s in providers.SIGNATURES} & set(providers.PENDING_EVIDENCE))

    def test_registrar_is_never_taken_for_the_dns_host(self):
        # a domain registered at a registrar whose NS point elsewhere is identified by the NS records only
        self.assertEqual(providers.identify(["ns1.shop-owner.example"]).code, "")

    def test_every_signature_declares_evidence_status_and_honest_support(self):
        for signature in providers.SIGNATURES:
            with self.subTest(signature.code):
                if signature.confidence == providers.HIGH:
                    self.assertTrue(signature.evidence_url and signature.reviewed_on)
                    self.assertEqual(signature.evidence_kind, providers.VENDOR_DOCUMENTATION)  # HIGH needs the vendor's own documentation
                if signature.evidence_kind == providers.THIRD_PARTY_OBSERVATION:
                    self.assertNotEqual(signature.confidence, providers.HIGH)
                self.assertEqual(signature.support_level, providers.GENERIC)


class CustomerSafetyTests(unittest.TestCase):
    def test_every_issue_code_has_a_persian_customer_message_without_internals(self):
        all_codes = [getattr(dd, name) for name in dir(dd) if name.isupper() and isinstance(getattr(dd, name), str) and getattr(dd, name) in dd.CUSTOMER_MESSAGES]
        self.assertEqual(set(all_codes), set(dd.CUSTOMER_MESSAGES))
        for code, message in dd.CUSTOMER_MESSAGES.items():
            with self.subTest(code):
                self.assertTrue(any("\u0600" <= ch <= "\u06ff" for ch in message))
                for forbidden in ("Traceback", "Exception", "dns.", "10.", "169.254", "Errno", "rastisi-verify="):
                    self.assertNotIn(forbidden, message)

    def test_operator_detail_is_separate_from_the_customer_message(self):
        client = zone(FakeClient())
        client.set(NS1, "A", ok("10.0.0.7"))
        issue = next(i for i in dd.classify(dd.discover(HOST, client), expected(verification_name="")) if i.code == dd.PROHIBITED_NAMESERVER)
        self.assertIn("prohibited", issue.detail)
        self.assertNotIn("prohibited", issue.customer_message)


if __name__ == "__main__":
    unittest.main()
