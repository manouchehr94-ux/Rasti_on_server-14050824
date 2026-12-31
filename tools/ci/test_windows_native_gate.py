"""Regression contract for the explicit platform-specific gate."""
import ast
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class WindowsNativeGateTests(unittest.TestCase):
    def test_linux_discovery_does_not_include_platform_skip(self):
        path = ROOT / "apps/storefront_builder/tests/test_owner_qa_windows_preflight_transport.py"
        source = path.read_text()
        tree = ast.parse(source)
        self.assertNotIn("skipUnless", source)
        self.assertEqual(sum(isinstance(n, ast.FunctionDef) and n.name.startswith("test_") for n in ast.walk(tree)), 2)

    def test_native_gate_is_required_and_not_conditional(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text()
        native, gate = workflow.split("  windows-native:\n", 1)[1].split("  policy-gate:\n", 1)
        self.assertIn("runs-on: windows-2022", native)
        self.assertIn("tools.qa.test_native_windows_powershell", native)
        self.assertNotIn("continue-on-error", native)
        self.assertNotIn("\n    if:", native)
        self.assertIn("deploy-rehearsal, windows-native]", gate)
        self.assertIn("needs.windows-native.result != 'success'", gate)
        self.assertIn("run: exit 1", gate)
        self.assertIn('python3 -I -B "$trusted/gate.py" gate', gate)
