from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from change_policy import Change
from ui_shadow import CSS, classify, run_checks

EVENT = {"pull_request": {"base": {"ref": "main", "sha": "base"}, "head": {"sha": "head"}}}
EDIT = Change("M", CSS, "100644", "100644")


class UIShadowPolicyTests(unittest.TestCase):
    def route(self, changes, *, intent=None, css=b"table { width: 100%; }"):
        with patch("ui_shadow.git", side_effect=[b"tested\n", css]), patch(
            "ui_shadow.pr_diff", return_value=(changes, changes if intent is None else intent)
        ):
            return classify(EVENT, "tested")[0]

    def test_exact_css_only_edit_is_measured(self):
        self.assertEqual(self.route([EDIT]), "ui")

    def test_mixed_and_ambiguous_changes_stay_full(self):
        backend = Change("M", "apps/dashboard/views.py", "100644", "100644")
        self.assertEqual(self.route([EDIT, backend]), "full")
        self.assertEqual(self.route([EDIT], intent=[EDIT, backend]), "full")
        self.assertEqual(self.route([Change("T", CSS, "100644", "120000")]), "full")
        self.assertEqual(self.route([Change("D", CSS, "100644", "000000")]), "full")

    def test_css_resource_references_and_escapes_stay_full(self):
        for css in (b"@IMPORT 'other.css';", b"background: URL (image.png);",
                    b'background: image-set("external.svg" 1x);', rb"u\72l(example.svg)"):
            with self.subTest(css=css):
                self.assertEqual(self.route([EDIT], css=css), "full")

    def test_calibration_is_limited_to_shadow_implementation(self):
        files = [Change("A", "tools/ci/ui_shadow.py", "000000", "100644"),
                 Change("M", ".github/workflows/ci.yml", "100644", "100644")]
        self.assertEqual(self.route(files), "calibration")
        self.assertEqual(self.route([*files, EDIT]), "full")

    def test_git_failure_stays_full(self):
        with patch("ui_shadow.git", side_effect=subprocess.CalledProcessError(1, "git")):
            self.assertEqual(classify(EVENT, "tested")[0], "full")


    def test_skipped_browser_and_unrelated_failures_do_not_count_as_evidence(self):
        cases = (
            (0, "Ran 1 test in 1s\nOK (skipped=1)\n", False),
            (1, "Ran 1 test in 1s\nFAILED (failures=1)\n", True),
            (1, "AssertionError: False is not true : UI_SHADOW_LAYOUT_REGRESSION\n"
                "Ran 1 test in 1s\nFAILED (failures=1, errors=1)\n", True),
        )
        with TemporaryDirectory() as scratch:
            for code, log, broken in cases:
                result = subprocess.CompletedProcess([], code, "", log)
                with self.subTest(log=log), patch("ui_shadow.subprocess.run", return_value=result):
                    self.assertFalse(run_checks(Path(scratch), "probe", ("label",), broken=broken)["passed"])
