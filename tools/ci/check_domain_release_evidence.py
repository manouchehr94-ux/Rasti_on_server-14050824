"""Static release contracts. Supply the actual Windows launcher, outside the checkout."""
import os
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ReleaseContracts(unittest.TestCase):
    def test_r10_windows_pin_and_isolated_root(self):
        launcher = Path(os.environ["PR51_LAUNCHER"]).read_text(encoding="utf-8-sig")
        sha = os.environ["PR51_EXPECTED_SHA"]
        self.assertRegex(sha, r"^[0-9a-f]{40}$")
        self.assertIn(f'$ExpectedSha = "{sha}"', launcher)
        self.assertIn(f'RastiSiDomainPreview-{sha[:8]}', launcher)
        self.assertIn('"checkout", "--detach", $ExpectedSha', launcher)
        self.assertIn('$head.ToLowerInvariant() -ne $ExpectedSha.ToLowerInvariant()', launcher)

    def test_r11_edge_workflow(self):
        import yaml
        workflow = yaml.safe_load((ROOT / ".github/workflows/domain-edge-integration.yml").read_text())
        runs = [step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step]
        for module in ("edge_agent_integration", "edge_agent_acme", "domain_e2e_pebble",
                       "domain_storefront_acceptance", "domain_original_scenarios_pebble", "edge_agent_scale"):
            self.assertTrue((ROOT / "apps/stores/tests_edge" / (module + ".py")).is_file())
            self.assertTrue(any("apps.stores.tests_edge." + module in run for run in runs), module)

    def test_r12_local_status_and_pending_gates(self):
        status = (ROOT / "docs/PROJECT_STATUS.md").read_text(encoding="utf-8")
        self.assertIn("0030 تا 0035", status)
        self.assertIn("وضعیت اعمال 0029 در همهٔ محیط‌ها احراز نشده", status)
        self.assertIn("به معنی انتشار یا تأیید آمادگی تولید نیست", status)


if __name__ == "__main__":
    unittest.main()
