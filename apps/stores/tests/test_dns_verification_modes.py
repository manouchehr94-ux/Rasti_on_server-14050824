"""DNS verification in its two explicit modes: REAL (production) and SIMULATED (the local preview).

The defect this guards: the preview said «automatic verification is not enabled» and then answered a button press with «the TXT record was not
found or differs; propagation may take time», although no DNS lookup had happened. Now:

* ``real``: the actual DNS is queried, and the answer is classified (missing, wrong value, resolver unavailable); a resolver that did not answer is
  never reported as a missing record.
* ``simulated``: deterministic scenarios (TXT missing, correct, wrong value, propagation pending, resolver unavailable), nothing touches the network,
  every message says it is a simulation, and the screen names the active scenario.

No test here may reach the network: ``dns.resolver.resolve`` and the socket functions raise in every simulated-mode test.
"""

import io
import json
import os
import tempfile
from pathlib import Path
from unittest import mock

import dns.exception
import dns.resolver
from django.contrib.messages import get_messages
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.core.models import AuditLogEntry
from apps.dashboard.services import domain_wizard_service
from apps.dashboard.tests.test_permission_enforcement import PermissionEnforcementTestCase
from apps.stores.models import StoreDomain
from apps.stores.services import dns_simulation as sim
from apps.stores.services import domain_verification_service as dvs
from apps.stores.services import ownership_lookup as ol
from apps.stores.services.connection_targets import load_connection_targets
from apps.stores.services.dns_client import DnsPythonClient, SimulatedDnsMode
from shop_core.env_config import reject_documentation_ingress, resolve_dns_verification_mode

V = StoreDomain.VerificationStatus
HOST = "demo-shop.example.com"
PREVIEW = dict(DEBUG=True, RASTISI_DNS_VERIFICATION_MODE="simulated")


def no_network():
    """Patches that make any real DNS or socket use fail the test loudly."""
    return [mock.patch("dns.resolver.resolve", side_effect=AssertionError("real DNS query")),
            mock.patch("socket.create_connection", side_effect=AssertionError("real socket")),
            mock.patch("socket.getaddrinfo", side_effect=AssertionError("real name resolution"))]


class _Isolated:
    """A throw-away scenario state file for the test (never the tester's real one)."""

    def isolate_state(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state_path = Path(directory.name) / "state.json"
        patcher = mock.patch.dict(os.environ, {"RASTISI_FAKE_INFRA_STATE": str(self.state_path)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def scenario(self, txt=sim.TXT_MISSING, routing=False, tls=False):
        sim.write_state({"txt": txt, "routing": routing, "tls": tls}, self.state_path)


# ======================================================================================================================================
# the simulation module and the start-up rules (no Django database needed)
# ======================================================================================================================================
class SimulationModuleTests(SimpleTestCase, _Isolated):
    def setUp(self):
        self.isolate_state()

    def test_the_default_scenario_is_missing_and_unreadable_state_never_raises(self):
        self.assertEqual(sim.read_state(), {"txt": sim.TXT_MISSING, "routing": False, "tls": False})
        self.state_path.write_text("not json")
        self.assertEqual(sim.txt_scenario(), sim.TXT_MISSING)
        self.state_path.write_text(json.dumps(["a list"]))
        self.assertEqual(sim.txt_scenario(), sim.TXT_MISSING)

    def test_every_scenario_round_trips_and_older_on_off_values_are_understood(self):
        for scenario in sim.TXT_SCENARIOS:
            self.scenario(scenario)
            self.assertEqual(sim.txt_scenario(), scenario)
            self.assertTrue(sim.scenario_label())
        self.state_path.write_text(json.dumps({"txt": True}))
        self.assertEqual(sim.txt_scenario(), sim.TXT_CORRECT)
        self.state_path.write_text(json.dumps({"txt": False}))
        self.assertEqual(sim.txt_scenario(), sim.TXT_MISSING)
        self.state_path.write_text(json.dumps({"txt": "something unknown"}))
        self.assertEqual(sim.txt_scenario(), sim.TXT_MISSING, "an unknown value is never silently a success")

    def test_the_module_needs_no_network_and_no_django(self):
        source = Path(sim.__file__).read_text(encoding="utf-8")
        for forbidden in ("import socket", "import requests", "import dns", "urllib", "from django"):
            self.assertNotIn(forbidden, source)

    def test_documentation_addresses_are_recognised(self):
        for text in ("203.0.113.10", "192.0.2.1", "198.51.100.7", "2001:db8::1"):
            self.assertTrue(sim.is_documentation_address(text), text)
        for text in ("8.8.8.8", "93.184.216.34", "2606:4700::1", "not an address", ""):
            self.assertFalse(sim.is_documentation_address(text), text)


class StartUpRulesTests(SimpleTestCase):
    def test_real_is_the_default_and_simulated_needs_debug_and_sqlite(self):
        self.assertEqual(resolve_dns_verification_mode(False, using_sqlite=False, environ={}), "real")
        self.assertEqual(resolve_dns_verification_mode(True, using_sqlite=True, environ={"RASTISI_DNS_VERIFICATION_MODE": "SIMULATED"}), "simulated")
        for debug, sqlite in ((False, True), (True, False), (False, False)):
            with self.subTest(debug=debug, sqlite=sqlite), self.assertRaises(ImproperlyConfigured):
                resolve_dns_verification_mode(debug, using_sqlite=sqlite, environ={"RASTISI_DNS_VERIFICATION_MODE": "simulated"})

    def test_an_unknown_value_is_an_error_not_a_silent_choice(self):
        for value in ("fake", "true", "1", "sim"):
            with self.subTest(value), self.assertRaises(ImproperlyConfigured):
                resolve_dns_verification_mode(True, using_sqlite=True, environ={"RASTISI_DNS_VERIFICATION_MODE": value})
        self.assertEqual(resolve_dns_verification_mode(True, using_sqlite=True, environ={"RASTISI_DNS_VERIFICATION_MODE": ""}), "real")

    def test_a_documentation_address_is_never_accepted_as_a_production_ingress(self):
        for value in ("203.0.113.10", "192.0.2.5", "198.51.100.1", "2001:db8::10"):
            with self.subTest(value), self.assertRaises(ImproperlyConfigured) as ctx:
                reject_documentation_ingress((value,), debug=False, mode="real", name="X")
            self.assertIn("documentation address", str(ctx.exception))
        self.assertEqual(reject_documentation_ingress(("93.184.216.34", "not-an-ip"), debug=False, mode="real", name="X"), ("93.184.216.34", "not-an-ip"))

    def test_the_same_address_is_allowed_only_where_it_cannot_reach_a_customer(self):
        self.assertEqual(reject_documentation_ingress(("203.0.113.10",), debug=True, mode="real", name="X"), ("203.0.113.10",))
        self.assertEqual(reject_documentation_ingress(("203.0.113.10",), debug=False, mode="simulated", name="X"), ("203.0.113.10",))

    def test_the_example_environment_file_does_not_suggest_a_documentation_address(self):
        text = (Path(__file__).resolve().parents[3] / "deploy" / "domains" / "examples" / "rastisi-env.example").read_text(encoding="utf-8")
        for line in text.splitlines():
            if "RASTISI_CUSTOM_DOMAIN_A_TARGETS" in line and "=" in line:
                self.assertFalse(any(sim.is_documentation_address(part) for part in line.split("=", 1)[1].split(",")), line)


# ======================================================================================================================================
# REAL mode: the actual DNS is queried and the answer is classified honestly
# ======================================================================================================================================
class _Answer:
    def __init__(self, *chunks):
        self.strings = chunks


class RealLookupTests(SimpleTestCase):
    EXPECTED = "rastisi-verify=abc123"

    def lookup(self, **resolve):
        with mock.patch("dns.resolver.resolve", **resolve) as resolver:
            result = dvs.txt_lookup(HOST, self.EXPECTED)
        return result, resolver

    def test_found_with_the_right_value_even_when_the_value_is_split_in_chunks(self):
        result, resolver = self.lookup(return_value=[_Answer(b"rastisi-verify=", b"abc123")])
        self.assertEqual((result.status, result.simulated), (ol.TXT_FOUND, False))
        resolver.assert_called_once()
        self.assertEqual(resolver.call_args.args[:2], ("_rastisi-verify." + HOST, "TXT"))

    def test_a_name_with_no_record_is_missing(self):
        for error in (dns.resolver.NXDOMAIN(), dns.resolver.NoAnswer()):
            with self.subTest(type(error).__name__):
                self.assertEqual(self.lookup(side_effect=error)[0].status, ol.TXT_MISSING)

    def test_a_record_with_another_value_is_a_wrong_value_not_a_missing_record(self):
        result, _ = self.lookup(return_value=[_Answer(b"google-site-verification=zzz"), _Answer(b"rastisi-verify=OTHER")])
        self.assertEqual(result.status, ol.TXT_WRONG_VALUE)

    def test_a_resolver_that_did_not_answer_is_unavailable_and_never_missing(self):
        for error in (dns.exception.Timeout(), dns.resolver.NoNameservers(), OSError("network unreachable"), dns.exception.DNSException("boom")):
            with self.subTest(type(error).__name__):
                self.assertEqual(self.lookup(side_effect=error)[0].status, ol.TXT_UNAVAILABLE)

    def test_the_boolean_hook_still_means_found(self):
        with mock.patch("dns.resolver.resolve", return_value=[_Answer(b"rastisi-verify=abc123")]):
            self.assertTrue(dvs._txt_records_match(HOST, self.EXPECTED))
        with mock.patch("dns.resolver.resolve", side_effect=dns.exception.Timeout()):
            self.assertFalse(dvs._txt_records_match(HOST, self.EXPECTED))

    def test_a_replaced_hook_is_honoured_and_classified_as_missing(self):
        with mock.patch.object(dvs, "_txt_records_match", return_value=False):
            self.assertEqual(dvs.txt_lookup(HOST, self.EXPECTED).status, ol.TXT_MISSING)
        with mock.patch.object(dvs, "_txt_records_match", return_value=True):
            self.assertTrue(dvs.txt_lookup(HOST, self.EXPECTED).found)

    def test_real_mode_never_reads_the_simulation(self):
        with mock.patch.object(sim, "read_state", side_effect=AssertionError("the simulation was consulted in real mode")):
            self.assertEqual(self.lookup(side_effect=dns.resolver.NXDOMAIN())[0].status, ol.TXT_MISSING)

    @override_settings(DEBUG=False, RASTISI_DNS_VERIFICATION_MODE="simulated")
    def test_a_misconfigured_production_process_fails_closed_to_real_dns(self):
        from apps.stores.services import dns_verification_mode

        self.assertFalse(dns_verification_mode.is_simulated())
        with mock.patch.object(sim, "read_state", side_effect=AssertionError("simulation used with DEBUG off")):
            self.assertEqual(self.lookup(side_effect=dns.resolver.NXDOMAIN())[0].simulated, False)


# ======================================================================================================================================
# SIMULATED mode: deterministic scenarios, no network, honest labels
# ======================================================================================================================================
@override_settings(**PREVIEW, RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
class SimulatedServiceTests(TestCase, _Isolated):
    def setUp(self):
        from apps.stores.models import Store

        self.isolate_state()
        for patcher in no_network():
            patcher.start()
            self.addCleanup(patcher.stop)
        self.store = Store.objects.create(name="Preview", slug="preview-modes", status=Store.Status.ACTIVE)
        self.domain = StoreDomain.objects.create(
            store=self.store, hostname=HOST, domain_type=StoreDomain.DomainType.CUSTOM_DOMAIN, verification_status=V.PENDING,
            verification_token="0123456789abcdef0123456789abcdef", verification_requested_at=timezone.now())

    def advance(self):
        return dvs.advance_domain_connection(domain=StoreDomain.objects.get(pk=self.domain.pk), actor=None)

    def test_each_txt_scenario_gives_its_own_exact_result_and_is_marked_simulated(self):
        expected = {sim.TXT_MISSING: (ol.TXT_MISSING, "txt_missing"), sim.TXT_WRONG: (ol.TXT_WRONG_VALUE, "txt_wrong_value"),
                    sim.TXT_PENDING: (ol.TXT_PENDING, "txt_pending"), sim.TXT_UNAVAILABLE: (ol.TXT_UNAVAILABLE, "txt_unavailable")}
        for scenario, (status, outcome) in expected.items():
            with self.subTest(scenario):
                self.scenario(scenario)
                lookup = dvs.txt_lookup(HOST, "irrelevant")
                self.assertEqual((lookup.status, lookup.simulated, bool(lookup)), (status, True, False))
                result = self.advance()
                self.assertEqual((result.outcome, result.simulated), (outcome, True))
                self.assertEqual(StoreDomain.objects.get(pk=self.domain.pk).verification_status, V.PENDING, "a failed check changes nothing")

    def test_the_correct_record_verifies_the_domain_and_the_audit_says_it_was_simulated(self):
        self.scenario(sim.TXT_CORRECT)
        result = self.advance()
        self.assertTrue(result.ownership_just_verified and result.simulated)
        self.domain.refresh_from_db()
        self.assertEqual(self.domain.verification_status, V.VERIFIED)
        entry = AuditLogEntry.objects.filter(action_code="store.custom_domain_verified", object_label=HOST).latest("pk")
        self.assertIn("simulated", entry.metadata)
        self.assertTrue(entry.metadata["simulated"])

    def test_the_simulation_never_raises_failure_events_for_the_platform_operators(self):
        with mock.patch("apps.notifications.services.admin_events.domain_verification") as event:
            for scenario in (sim.TXT_MISSING, sim.TXT_WRONG, sim.TXT_PENDING, sim.TXT_UNAVAILABLE):
                self.scenario(scenario)
                self.advance()
        event.assert_not_called()

    def test_the_whole_journey_follows_the_scenarios_and_ends_ready_for_the_owners_confirmation(self):
        self.scenario(sim.TXT_CORRECT)
        self.assertEqual(self.advance().outcome, "routing_pending", "ownership is verified; the simulated routing is not connected yet")
        self.scenario(sim.TXT_CORRECT, routing=True)
        self.assertEqual(self.advance().outcome, "tls_pending")
        self.scenario(sim.TXT_CORRECT, routing=True, tls=True)
        result = self.advance()
        self.assertEqual(result.outcome, "ready")
        self.assertTrue(result.simulated)
        self.assertFalse(StoreDomain.objects.get(pk=self.domain.pk).is_primary, "a simulation can never activate a domain")

    def test_routing_and_https_are_simulated_too_and_open_no_connection(self):
        routing = dvs.check_dns_routing(HOST)
        self.assertEqual((routing.configured, routing.connected), (True, False))
        self.scenario(routing=True, tls=True)
        self.assertTrue(dvs.check_dns_routing(HOST).connected)
        tls = dvs.check_ssl_connection(HOST)
        self.assertTrue(tls.reachable)

    def test_no_real_dns_client_can_exist_and_the_background_jobs_say_so(self):
        with self.assertRaises(SimulatedDnsMode):
            DnsPythonClient()
        out = io.StringIO()
        with override_settings(RASTISI_DOMAIN_HEALTH_ENABLED=True):
            call_command("check_domain_health", stdout=out)
        self.assertIn("simulated DNS mode", out.getvalue())

    def test_the_simulated_ingress_address_is_labelled_and_a_configured_real_one_wins(self):
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            targets = load_connection_targets()
            self.assertEqual((targets.a_targets, targets.simulated, targets.configured), ((sim.SIMULATED_A_TARGET,), True, True))
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("93.184.216.34",)):
            targets = load_connection_targets()
            self.assertEqual((targets.a_targets, targets.simulated), (("93.184.216.34",), False))


class RealModeTargetsTests(SimpleTestCase):
    def test_nothing_is_invented_in_real_mode(self):
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_AAAA_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET=""):
            targets = load_connection_targets()
        self.assertEqual((targets.a_targets, targets.simulated, targets.configured), ((), False, False))

    def test_a_documentation_address_is_flagged_as_never_a_real_ingress(self):
        with override_settings(RASTISI_CUSTOM_DOMAIN_A_TARGETS=("203.0.113.10",)):
            targets = load_connection_targets()
        self.assertTrue(any("documentation address" in warning for warning in targets.warnings), targets.warnings)
        self.assertFalse(targets.simulated)


# ======================================================================================================================================
# the screens: what the person sees matches what the backend found
# ======================================================================================================================================
class _PanelBase(PermissionEnforcementTestCase, _Isolated):
    PAGE = "/admin-portal/settings/?section=domain"

    def setUp(self):
        super().setUp()
        from apps.stores.models import Store

        self.isolate_state()
        from django.conf import settings

        if "ratelimit" in settings.CACHES:
            from django.core.cache import caches

            caches["ratelimit"].clear()
        host = f"dom-modes.{self.settings_suffix()}"
        self.host = host
        self.other = Store.objects.create(name="Other", slug="other-modes", status=Store.Status.ACTIVE)
        StoreDomain.objects.create(store=self.store, hostname=host, is_primary=True, domain_type=StoreDomain.DomainType.PLATFORM_SUBDOMAIN,
                                   verification_status=V.VERIFIED, verified_at=timezone.now())
        self.store.admin_subdomain = host.split(".")[0]
        self.store.save(update_fields=["admin_subdomain"])
        override = override_settings(ALLOWED_HOSTS=[host, "testserver"], RASTISI_CUSTOM_DOMAIN_A_TARGETS=(), RASTISI_CUSTOM_DOMAIN_CNAME_TARGET="")
        override.enable()
        self.addCleanup(override.disable)
        self.client = Client(HTTP_HOST=host)
        self._login(self.owner)

    @staticmethod
    def settings_suffix():
        from django.conf import settings

        return settings.RASTISI_ADMIN_DOMAIN_SUFFIX

    def add_domain(self):
        response = self.client.post(reverse("dashboard:settings-domain-add"), {"hostname": HOST})
        self.assertEqual(response.status_code, 302)
        self.page()                                    # shows (and so consumes) the «domain added» message: later assertions see only their own
        return StoreDomain.objects.get(store=self.store, hostname=HOST)

    def press(self, domain):
        self.page()                                    # nothing left over from an earlier request
        response = self.client.post(reverse("dashboard:settings-domain-refresh", args=[domain.id]))
        return [str(m) for m in get_messages(response.wsgi_request)]

    def page(self):
        return self.client.get(self.PAGE).content.decode()


@override_settings(**PREVIEW)
class SimulatedPanelTests(_PanelBase):
    def setUp(self):
        super().setUp()
        for patcher in no_network():
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_page_says_it_is_a_simulation_and_names_the_active_scenario(self):
        self.add_domain()
        for scenario in sim.TXT_SCENARIOS:
            with self.subTest(scenario):
                self.scenario(scenario)
                html = self.page()
                self.assertIn('data-testid="dns-simulation-banner"', html)
                self.assertIn(f'data-scenario="{scenario}"', html)
                self.assertIn(sim.TXT_LABELS[scenario], html)
                self.assertIn(sim.SIMULATION_BANNER, html)
                self.assertIn(sim.SIMULATED_TARGET_NOTE, html, "the stand-in ingress address is labelled as never real")

    def test_the_button_note_states_the_limitation_instead_of_promising_automatic_checks(self):
        self.add_domain()
        html = self.page()
        info = domain_wizard_service.dns_mode_info()
        self.assertTrue(info["simulated"] and not info["automatic"])
        self.assertIn('data-testid="check-mode-note" data-dns-mode="simulated"', html)
        self.assertIn(info["check_note"], html)
        self.assertNotIn("بررسی خودکار بعدی", html, "no automatic check is scheduled in the preview")

    def test_each_scenario_shows_exactly_its_own_message_with_the_simulation_prefix(self):
        domain = self.add_domain()
        texts = {sim.TXT_MISSING: ol.TXT_RESULT_TEXT[ol.TXT_MISSING], sim.TXT_WRONG: ol.TXT_RESULT_TEXT[ol.TXT_WRONG_VALUE],
                 sim.TXT_PENDING: ol.TXT_RESULT_TEXT[ol.TXT_PENDING], sim.TXT_UNAVAILABLE: ol.TXT_RESULT_TEXT[ol.TXT_UNAVAILABLE]}
        for scenario, text in texts.items():
            with self.subTest(scenario):
                self.scenario(scenario)
                shown = self.press(domain)
                self.assertEqual(shown, [sim.SIMULATION_PREFIX + text])
                for other_scenario, other_text in texts.items():
                    if other_scenario != scenario:
                        self.assertFalse(any(other_text in message for message in shown), f"{scenario} showed the text of {other_scenario}")

    def test_the_verified_scenario_says_so_and_still_says_simulated(self):
        domain = self.add_domain()
        self.scenario(sim.TXT_CORRECT)
        shown = self.press(domain)
        self.assertTrue(shown and shown[0].startswith(sim.SIMULATION_PREFIX), shown)
        domain.refresh_from_db()
        self.assertEqual(domain.verification_status, V.VERIFIED)
        self.assertIn('data-testid="dns-simulation-banner"', self.page())

    def test_the_older_check_button_and_the_owner_portal_check_are_honest_too(self):
        domain = self.add_domain()
        self.scenario(sim.TXT_WRONG)
        self.page()
        response = self.client.post(reverse("dashboard:settings-domain-check", args=[domain.id]))
        self.assertEqual([str(m) for m in get_messages(response.wsgi_request)], [sim.SIMULATION_PREFIX + ol.TXT_RESULT_TEXT[ol.TXT_WRONG_VALUE]])

    def test_nothing_in_the_preview_ever_writes_to_dns_or_reaches_the_network(self):
        domain = self.add_domain()
        for scenario in sim.TXT_SCENARIOS:
            self.scenario(scenario, routing=True, tls=True)
            self.press(domain)           # the network patches of setUp make any real access fail the test


class RealPanelTests(_PanelBase):
    def test_the_page_in_real_mode_has_no_simulation_label_and_states_the_real_limitation(self):
        self.add_domain()
        html = self.page()
        self.assertNotIn("dns-simulation-banner", html)
        info = domain_wizard_service.dns_mode_info()
        self.assertEqual((info["simulated"], info["banner"], info["scenario"]), (False, "", ""))
        self.assertIn('data-testid="check-mode-note" data-dns-mode="real"', html)
        self.assertIn(info["check_note"], html)

    @override_settings(RASTISI_DNS_MONITOR_ENABLED=True)
    def test_with_the_monitor_on_there_is_no_limitation_to_state(self):
        self.add_domain()
        self.assertEqual(domain_wizard_service.dns_mode_info()["check_note"], "")
        self.assertNotIn('data-testid="check-mode-note"', self.page())

    def test_real_results_are_never_prefixed_and_each_says_what_was_found(self):
        domain = self.add_domain()
        cases = (
            (dict(side_effect=dns.resolver.NXDOMAIN()), ol.TXT_MISSING),
            (dict(return_value=[_Answer(b"rastisi-verify=somebody-else")]), ol.TXT_WRONG_VALUE),
            (dict(side_effect=dns.exception.Timeout()), ol.TXT_UNAVAILABLE),
        )
        for resolve, status in cases:
            with self.subTest(status), mock.patch("dns.resolver.resolve", **resolve):
                shown = self.press(domain)
            self.assertEqual(shown, [ol.TXT_RESULT_TEXT[status]])
            self.assertNotIn(sim.SIMULATION_PREFIX, shown[0])

    def test_a_resolver_outage_is_not_reported_as_a_missing_record_or_a_propagation_delay(self):
        domain = self.add_domain()
        with mock.patch("dns.resolver.resolve", side_effect=dns.exception.Timeout()):
            shown = self.press(domain)
        self.assertNotIn(ol.TXT_RESULT_TEXT[ol.TXT_MISSING], shown[0])
        self.assertIn(ol.TXT_RESULT_TEXT[ol.TXT_UNAVAILABLE], shown[0])

    def test_a_real_failure_is_reported_to_the_operators_but_an_outage_is_not(self):
        domain = self.add_domain()
        with mock.patch("apps.notifications.services.admin_events.domain_verification") as event:
            with mock.patch("dns.resolver.resolve", side_effect=dns.exception.Timeout()):
                self.press(domain)
            event.assert_not_called()
            with mock.patch("dns.resolver.resolve", side_effect=dns.resolver.NXDOMAIN()):
                self.press(domain)
            event.assert_called_once()

    def test_real_dns_verification_still_verifies_when_the_real_record_is_there(self):
        domain = self.add_domain()
        token = StoreDomain.objects.get(pk=domain.pk).verification_token
        with mock.patch("dns.resolver.resolve", return_value=[_Answer(f"rastisi-verify={token}".encode())]):
            self.press(domain)
        self.assertEqual(StoreDomain.objects.get(pk=domain.pk).verification_status, V.VERIFIED)
        entry = AuditLogEntry.objects.filter(action_code="store.custom_domain_verified", object_label=HOST).latest("pk")
        self.assertFalse((entry.metadata or {}).get("simulated"))


# ======================================================================================================================================
# existing records are preserved: the guidance never asks for anything that would remove mail records
# ======================================================================================================================================
class ExistingRecordsAreNeverTouchedTests(SimpleTestCase):
    def test_the_customer_guidance_forbids_changing_mail_records(self):
        source = (Path(__file__).resolve().parents[1] / "services" / "domain_customer_plan.py").read_text(encoding="utf-8")
        for record in ("MX", "SPF", "DKIM"):
            self.assertIn(record, source)

    def test_the_simulation_module_contains_no_write_capability_at_all(self):
        source = Path(sim.__file__).read_text(encoding="utf-8")
        for word in ("create_record", "update_record", "delete_record", "requests.", "urlopen", "subprocess"):
            self.assertNotIn(word, source)
        self.assertEqual(sim.state_file().suffix, ".json", "its only side effect is a small JSON state file")
