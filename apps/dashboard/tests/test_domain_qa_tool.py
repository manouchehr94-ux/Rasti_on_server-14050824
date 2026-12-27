"""The QA-only preview tool: inert unless explicitly started, it patches nothing in the application, it only starts the server in the explicit
simulated DNS mode and flips the scenario in a small state file, and it never reaches the network."""

import importlib.util
import io
import json
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase

from apps.stores.services import dns_simulation as sim

TOOL = Path(__file__).resolve().parents[3] / "tools" / "domain_qa" / "fake_infra_server.py"


def load():
    spec = importlib.util.spec_from_file_location("fake_infra_server_under_test", TOOL)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeInfraToolTests(SimpleTestCase):
    def run_tool(self, module, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = module.main(list(argv))
        return code, out.getvalue()

    def test_importing_the_tool_patches_nothing(self):
        from apps.stores.services import domain_verification_service as dvs

        before = (dvs._txt_records_match, dvs.check_dns_routing, dvs.check_ssl_connection, dvs.txt_lookup)
        load()
        self.assertEqual((dvs._txt_records_match, dvs.check_dns_routing, dvs.check_ssl_connection, dvs.txt_lookup), before)

    def test_the_tool_no_longer_monkeypatches_the_service_at_all(self):
        source = TOOL.read_text(encoding="utf-8")
        for assignment in ("dvs._txt_records_match =", "dvs.check_dns_routing =", "dvs.check_ssl_connection =", "install_fakes"):
            self.assertNotIn(assignment, source)
        self.assertIn('os.environ["RASTISI_DNS_VERIFICATION_MODE"] = "simulated"', source)

    def test_every_scenario_can_be_selected_and_only_the_state_file_changes(self):
        module = load()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "STATE_FILE", Path(tmp) / "state.json"), \
                mock.patch("dns.resolver.resolve", side_effect=AssertionError("network")), \
                mock.patch("socket.create_connection", side_effect=AssertionError("network")):
            self.assertEqual(module.read_state(), {"txt": sim.TXT_MISSING, "routing": False, "tls": False})
            for scenario in sim.TXT_SCENARIOS:
                code, out = self.run_tool(module, "set", "txt", scenario)
                self.assertEqual(code, 0)
                self.assertEqual(json.loads(out)["txt"], scenario)
                self.assertEqual(module.read_state()["txt"], scenario)
            self.run_tool(module, "set", "txt", "on")
            self.assertEqual(module.read_state()["txt"], sim.TXT_CORRECT)
            self.run_tool(module, "set", "txt", "off")
            self.assertEqual(module.read_state()["txt"], sim.TXT_MISSING)
            self.run_tool(module, "set", "routing", "on")
            self.run_tool(module, "set", "tls", "on")
            self.assertEqual(module.read_state(), {"txt": sim.TXT_MISSING, "routing": True, "tls": True})
            code, out = self.run_tool(module, "status")
            self.assertEqual((code, json.loads(out)["txt_label"]), (0, sim.TXT_LABELS[sim.TXT_MISSING]))
            self.run_tool(module, "reset")
            self.assertEqual(module.read_state(), {"txt": sim.TXT_MISSING, "routing": False, "tls": False})

    def test_it_refuses_unknown_commands_and_unknown_scenarios(self):
        module = load()
        for argv in (["set", "bogus", "on"], ["set", "txt", "nonsense"], ["set", "routing", "maybe"], ["explode"]):
            with self.subTest(argv):
                self.assertEqual(self.run_tool(module, *argv)[0], 2)
