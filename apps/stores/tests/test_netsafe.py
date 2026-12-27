"""Phase 2/3 network-safety boundary (SSRF + DNS rebinding). Standard library only."""

import http.server
import socket
import ssl
import threading
import unittest
from unittest import mock

from apps.stores.services import netsafe
from apps.stores.tests.testpki import make_pki

PROHIBITED = [
    "127.0.0.1", "127.255.255.254", "0.0.0.0", "10.1.2.3", "172.16.0.1", "172.31.255.255", "192.168.1.1",
    "169.254.169.254", "100.64.0.1", "100.100.100.200", "192.0.2.1", "198.51.100.7", "203.0.113.9", "198.18.0.1",
    "224.0.0.1", "240.0.0.1", "255.255.255.255", "::1", "::", "fe80::1", "fc00::1", "fd00:ec2::254", "ff02::1",
    "::ffff:127.0.0.1", "::ffff:8.8.8.8", "64:ff9b::808:808", "2002:7f00:1::1", "2001:db8::1",
]
PUBLIC = ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111", "2a00:1450:4001:81b::200e"]


class ValidateAddressTests(unittest.TestCase):
    def test_prohibited_addresses_are_refused(self):
        for address in PROHIBITED:
            with self.subTest(address=address), self.assertRaises(netsafe.NetworkSafetyError) as ctx:
                netsafe.validate_address(address)
            self.assertEqual(ctx.exception.category, "prohibited_destination")

    def test_public_addresses_are_accepted(self):
        for address in PUBLIC:
            with self.subTest(address=address):
                self.assertEqual(str(netsafe.validate_address(address)), address)

    def test_garbage_is_not_an_address(self):
        for value in ("", "example.com", "999.1.1.1", "1.2.3"):
            with self.subTest(value=value), self.assertRaises(netsafe.NetworkSafetyError):
                netsafe.validate_address(value)


class ResolveTests(unittest.TestCase):
    def policy(self, answers):
        calls = []

        def resolver(host):
            calls.append(host)
            return list(answers)

        return netsafe.ProbePolicy(resolver=resolver), calls

    def test_all_public_answers_pass_and_resolver_is_called_once(self):
        policy, calls = self.policy(["8.8.8.8", "2606:4700:4700::1111"])
        self.assertEqual(netsafe.resolve_public_addresses("Shop.Example.com.", policy), ("8.8.8.8", "2606:4700:4700::1111"))
        self.assertEqual(calls, ["shop.example.com"])

    def test_one_prohibited_address_in_a_mixed_answer_refuses_everything(self):
        policy, _ = self.policy(["8.8.8.8", "10.0.0.5"])
        with self.assertRaises(netsafe.NetworkSafetyError) as ctx:
            netsafe.resolve_public_addresses("shop.example.com", policy)
        self.assertEqual(ctx.exception.category, "prohibited_destination")

    def test_ip_literal_is_not_accepted_as_a_hostname(self):
        policy, calls = self.policy(["8.8.8.8"])
        for host in ("8.8.8.8", "[2606:4700:4700::1111]", ""):
            with self.subTest(host=host), self.assertRaises(netsafe.NetworkSafetyError) as ctx:
                netsafe.resolve_public_addresses(host, policy)
            self.assertEqual(ctx.exception.category, "invalid_host")
        self.assertEqual(calls, [])

    def test_dns_failure_and_empty_answers(self):
        def boom(_host):
            raise socket.gaierror("nope")

        with self.assertRaises(netsafe.NetworkSafetyError) as ctx:
            netsafe.resolve_public_addresses("x.example.com", netsafe.ProbePolicy(resolver=boom))
        self.assertEqual(ctx.exception.category, "dns_failure")
        policy, _ = self.policy([])
        with self.assertRaises(netsafe.NetworkSafetyError):
            netsafe.resolve_public_addresses("x.example.com", policy)

    def test_oversized_answer_set_is_refused(self):
        policy, _ = self.policy([f"8.8.{i // 250}.{i % 250 + 1}" for i in range(netsafe.MAX_ADDRESSES + 1)])
        with self.assertRaises(netsafe.NetworkSafetyError):
            netsafe.resolve_public_addresses("x.example.com", policy)

    def test_public_message_never_contains_the_internal_detail(self):
        policy, _ = self.policy(["169.254.169.254"])
        try:
            netsafe.resolve_public_addresses("x.example.com", policy)
        except netsafe.NetworkSafetyError as exc:
            self.assertIn("169.254.169.254", exc.detail)
            self.assertNotIn("169.254", exc.public_message)


class RebindingTests(unittest.TestCase):
    def test_connection_goes_to_the_validated_ip_literal_not_the_name(self):
        answers = iter([["8.8.8.8"], ["127.0.0.1"], ["127.0.0.1"]])  # second lookup would rebind
        policy = netsafe.ProbePolicy(resolver=lambda host: next(answers))
        with mock.patch.object(netsafe, "_connect_pinned", side_effect=OSError("stop")) as connect:
            result = netsafe.probe_tls("shop.example.com", policy)
        self.assertFalse(result.reachable)
        self.assertEqual([c.args[0] for c in connect.call_args_list], ["8.8.8.8"])
        self.assertEqual(result.category, "connect_failed")

    def test_prohibited_resolution_never_opens_a_socket(self):
        policy = netsafe.ProbePolicy(resolver=lambda host: ["127.0.0.1"])
        with mock.patch.object(netsafe, "_connect_pinned") as connect, mock.patch("socket.create_connection") as raw:
            tls = netsafe.probe_tls("shop.example.com", policy)
            http_result = netsafe.http_get("shop.example.com", "/", policy)
        connect.assert_not_called()
        raw.assert_not_called()
        self.assertEqual(tls.category, "prohibited_destination")
        self.assertEqual(http_result.category, "prohibited_destination")
        self.assertNotIn("127.0.0.1", tls.public_error)

    def test_disallowed_port_and_bad_path_are_refused_before_any_lookup(self):
        calls = []
        policy = netsafe.ProbePolicy(resolver=lambda host: calls.append(host) or ["8.8.8.8"])
        self.assertEqual(netsafe.http_get("shop.example.com", "/", policy, port=6379).category, "invalid_host")
        self.assertEqual(netsafe.http_get("shop.example.com", "/a b", policy).category, "invalid_host")
        self.assertEqual(netsafe.http_get("shop.example.com", "/x\r\nHost: evil", policy).category, "invalid_host")
        self.assertEqual(netsafe.probe_tls("shop.example.com", policy, port=22).category, "invalid_host")
        self.assertEqual(calls, [])


class _Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = b"X" * 200_000 if self.path == "/big" else ("host=%s" % self.headers.get("Host")).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LoopbackHttpTests(unittest.TestCase):
    """Real sockets, but the policy explicitly allows loopback (test-only configuration)."""

    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def policy(self, **kw):
        return netsafe.ProbePolicy(
            resolver=lambda host: ["127.0.0.1"], extra_allowed_networks=("127.0.0.0/8",),
            allowed_ports=frozenset({self.port}), **kw,
        )

    def test_get_sends_the_customer_hostname_as_host_header(self):
        result = netsafe.http_get("shop.example.com", "/ping", self.policy(), port=self.port, tls=False)
        self.assertTrue(result.ok)
        self.assertEqual(result.status, 200)
        self.assertEqual(result.body, b"host=shop.example.com:%d" % self.port)

    def test_redirects_are_reported_and_never_followed(self):
        result = netsafe.http_get("shop.example.com", "/redirect", self.policy(), port=self.port, tls=False)
        self.assertTrue(result.is_redirect)
        self.assertEqual(result.status, 302)
        self.assertIn("169.254.169.254", result.headers["location"])  # reported for classification only

    def test_oversized_body_is_cut_off(self):
        result = netsafe.http_get("shop.example.com", "/big", self.policy(max_response_bytes=1024), port=self.port, tls=False)
        self.assertFalse(result.ok)
        self.assertEqual(result.category, "response_too_large")

    def test_without_the_test_allowance_loopback_is_refused(self):
        strict = netsafe.ProbePolicy(resolver=lambda host: ["127.0.0.1"], allowed_ports=frozenset({self.port}))
        self.assertEqual(netsafe.http_get("shop.example.com", "/", strict, port=self.port, tls=False).category,
                         "prohibited_destination")


class LoopbackTlsTests(unittest.TestCase):
    """Real TLS handshakes against a synthetic CA: SNI and hostname verification are preserved."""

    @classmethod
    def setUpClass(cls):
        cls.pki = make_pki()
        if cls.pki is None:
            raise unittest.SkipTest("openssl CLI not available; synthetic-CA TLS tests not executed")
        cert, key = cls.pki.issue("shop.example.com")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        cls.leaf = cert
        cls.listener = socket.socket()
        cls.listener.bind(("127.0.0.1", 0))
        cls.listener.listen(8)
        cls.port = cls.listener.getsockname()[1]
        cls.stop = False

        def serve():
            while not cls.stop:
                try:
                    conn, _ = cls.listener.accept()
                except OSError:
                    return
                try:
                    with context.wrap_socket(conn, server_side=True) as tls:
                        tls.recv(1024)
                        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                except (ssl.SSLError, OSError):
                    pass

        threading.Thread(target=serve, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.stop = True
        cls.listener.close()
        if cls.pki:
            cls.pki.cleanup()

    def policy(self, **kw):
        return netsafe.ProbePolicy(
            resolver=lambda host: ["127.0.0.1"], extra_allowed_networks=("127.0.0.0/8",),
            allowed_ports=frozenset({self.port}), ca_file=self.pki.ca_cert, **kw,
        )

    def test_matching_hostname_verifies_and_reports_expiry_and_fingerprint(self):
        result = netsafe.probe_tls("shop.example.com", self.policy(), port=self.port)
        self.assertTrue(result.reachable, result.detail)
        self.assertEqual(len(result.fingerprint_sha256), 64)
        self.assertIsNotNone(result.certificate_expires_at)
        self.assertEqual(result.address, "127.0.0.1")

    def test_a_certificate_for_another_hostname_is_rejected(self):
        result = netsafe.probe_tls("other.example.com", self.policy(), port=self.port)
        self.assertFalse(result.reachable)
        self.assertEqual(result.category, "tls_failed")

    def test_untrusted_issuer_is_rejected(self):
        policy = netsafe.ProbePolicy(
            resolver=lambda host: ["127.0.0.1"], extra_allowed_networks=("127.0.0.0/8",), allowed_ports=frozenset({self.port}),
        )
        self.assertEqual(netsafe.probe_tls("shop.example.com", policy, port=self.port).category, "tls_failed")

    def test_https_get_through_the_pinned_connection(self):
        result = netsafe.http_get("shop.example.com", "/", self.policy(), port=self.port)
        self.assertTrue(result.ok, result.detail)
        self.assertEqual((result.status, result.body), (200, b"ok"))


class StagingTrustTests(unittest.TestCase):
    """The additive staging trust anchor (the ACME staging CA's roots): strict validation is never relaxed, only one more root is trusted."""

    @classmethod
    def setUpClass(cls):
        LoopbackTlsTests.setUpClass.__func__(cls)
        cls.other_pki = make_pki()

    @classmethod
    def tearDownClass(cls):
        LoopbackTlsTests.tearDownClass.__func__(cls)
        if getattr(cls, "other_pki", None):
            cls.other_pki.cleanup()

    def policy(self, **kw):
        return netsafe.ProbePolicy(resolver=lambda host: ["127.0.0.1"], extra_allowed_networks=("127.0.0.0/8",), allowed_ports=frozenset({self.port}), **kw)

    def test_a_certificate_from_an_untrusted_staging_chain_is_rejected_by_default(self):
        self.assertEqual(netsafe.probe_tls("shop.example.com", self.policy(), port=self.port).category, "tls_failed")

    def test_with_the_staging_root_added_the_same_certificate_verifies_for_the_probe_and_the_identity_fetch(self):
        policy = self.policy(extra_ca_file=self.pki.ca_cert)
        self.assertTrue(netsafe.probe_tls("shop.example.com", policy, port=self.port).reachable)
        result = netsafe.http_get("shop.example.com", "/", policy, port=self.port)
        self.assertEqual((result.ok, result.status, result.body), (True, 200, b"ok"))

    def test_the_staging_root_never_relaxes_hostname_verification(self):
        policy = self.policy(extra_ca_file=self.pki.ca_cert)
        self.assertEqual(netsafe.probe_tls("other.example.com", policy, port=self.port).category, "tls_failed")

    def test_a_different_extra_root_does_not_make_this_chain_trusted(self):
        policy = self.policy(extra_ca_file=self.other_pki.ca_cert)
        self.assertEqual(netsafe.probe_tls("shop.example.com", policy, port=self.port).category, "tls_failed")

    def test_validation_stays_mandatory_in_the_context(self):
        context = netsafe._tls_context(self.policy(extra_ca_file=self.pki.ca_cert))
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreaterEqual(len(context.get_ca_certs()), len(netsafe._tls_context(self.policy()).get_ca_certs()) + 1)

    def test_the_setting_is_used_when_the_policy_does_not_name_a_file(self):
        from django.test import override_settings

        with override_settings(RASTISI_PROBE_EXTRA_CA_FILE=self.pki.ca_cert):
            self.assertTrue(netsafe.probe_tls("shop.example.com", self.policy(), port=self.port).reachable)
        with override_settings(RASTISI_PROBE_EXTRA_CA_FILE=""):
            self.assertEqual(netsafe.probe_tls("shop.example.com", self.policy(), port=self.port).category, "tls_failed")


if __name__ == "__main__":
    unittest.main()
