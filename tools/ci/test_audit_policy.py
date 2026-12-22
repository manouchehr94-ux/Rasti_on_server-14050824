"""The dependency-audit decisions (pure logic, canned pip-audit reports, and Pillow non-reachability)."""

import copy
import datetime
import io
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_policy as A  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
TODAY = datetime.date(2026, 11, 12)
EXC = {
    "exceptions": [
        {
            "package": "Pillow",
            "version": "12.3.0",
            "advisories": ["CVE-1", "CVE-2"],
            "owner": "o",
            "reason": "r",
            "reviewed_at": "2026-11-12",
            "expires": "2026-12-12",
            "auto_renew": False,
            "security_review": {"approved": True, "evidence": "unit-test fixture only"},
        }
    ]
}


def report(*vulns):
    deps = {}
    for name, version, vid in vulns:
        deps.setdefault((name, version), []).append({"id": vid, "fix_versions": ["13.0.0"], "aliases": []})
    return {
        "dependencies": [{"name": n, "version": v, "vulns": vs} for (n, v), vs in deps.items()]
        + [{"name": "django", "version": "5.2", "vulns": []}]
    }


class JudgeTests(unittest.TestCase):
    def test_listed_advisories_are_tolerated(self):
        problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), EXC, TODAY)
        self.assertEqual((problems, len(tolerated)), ([], 2))

    def test_unreviewed_exception_blocks_even_when_id_matches(self):
        exc = copy.deepcopy(EXC)
        for item in exc["exceptions"]:
            item.pop("security_review", None)
        problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
        self.assertEqual(tolerated, [])
        self.assertTrue(all("UNREVIEWED" in p for p in problems))

    def test_missing_or_empty_version_is_rejected(self):
        for bad_version in (None, "", "   "):
            exc = copy.deepcopy(EXC)
            if bad_version is None:
                exc["exceptions"][0].pop("version", None)
            else:
                exc["exceptions"][0]["version"] = bad_version
            problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
            self.assertEqual(tolerated, [], repr(bad_version))
            self.assertTrue(all("missing version" in p for p in problems) and len(problems) == 2, problems)

    def test_future_reviewed_at_is_rejected(self):
        exc = copy.deepcopy(EXC)
        exc["exceptions"][0]["reviewed_at"] = "2026-11-13"
        problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
        self.assertEqual(tolerated, [])
        self.assertTrue(all("future reviewed_at" in p for p in problems) and len(problems) == 2)

    def test_missing_reviewed_at_is_rejected(self):
        exc = copy.deepcopy(EXC)
        exc["exceptions"][0].pop("reviewed_at", None)
        problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
        self.assertEqual(tolerated, [])
        self.assertTrue(all("reviewed_at" in p for p in problems) and len(problems) == 2)

    def test_zero_day_negative_and_over_30_day_windows_are_rejected(self):
        for bad_expires in ("2026-11-12", "2026-11-11", "2026-12-13"):
            exc = copy.deepcopy(EXC)
            exc["exceptions"][0]["expires"] = bad_expires
            problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
            self.assertEqual(tolerated, [], bad_expires)
            self.assertTrue(all("exception window" in p for p in problems) and len(problems) == 2, (bad_expires, problems))

    def test_auto_renew_must_be_strict_boolean_false(self):
        for bad_value in ("MISSING", True, None, 0, "false"):
            exc = copy.deepcopy(EXC)
            if bad_value == "MISSING":
                exc["exceptions"][0].pop("auto_renew", None)
            else:
                exc["exceptions"][0]["auto_renew"] = bad_value
            problems, tolerated = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), exc, TODAY)
            self.assertEqual(tolerated, [], repr(bad_value))
            self.assertTrue(all("auto_renew" in p for p in problems) and len(problems) == 2, (bad_value, problems))

    def test_a_new_advisory_fails(self):
        problems, _ = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"), ("pillow", "12.3.0", "CVE-9"))), EXC, TODAY)
        self.assertEqual(len(problems), 1)
        self.assertTrue(problems[0].startswith("NEW advisory CVE-9"))

    def test_a_new_package_fails(self):
        problems, _ = A.judge(A.findings(report(("requests", "2.34.0", "CVE-5"))), {"exceptions": []}, TODAY)
        self.assertTrue(problems[0].startswith("NEW advisory"))

    def test_expired_exception_fails(self):
        problems, _ = A.judge(A.findings(report(("pillow", "12.3.0", "CVE-1"), ("pillow", "12.3.0", "CVE-2"))), EXC, datetime.date(2026, 12, 13))
        self.assertTrue(all(p.startswith("EXPIRED") for p in problems) and len(problems) == 2)

    def test_a_different_installed_version_needs_a_new_review(self):
        problems, _ = A.judge(A.findings(report(("pillow", "12.4.0", "CVE-1"), ("pillow", "12.4.0", "CVE-2"))), EXC, TODAY)
        self.assertIn("re-review", problems[0])

    def test_an_exception_for_a_fixed_package_is_stale_and_fails(self):
        problems, _ = A.judge(A.findings(report()), EXC, TODAY)
        self.assertEqual(len(problems), 2)
        self.assertTrue(all(p.startswith("STALE exception") for p in problems))


class ShippedExceptionsTests(unittest.TestCase):
    PILLOW_FIXTURE_EXC = {
        "_policy": "unit-test fixture modeling Pillow 13.0.0 CVE-2026-137940 temporary exception lifecycle",
        "exceptions": [
            {
                "package": "pillow",
                "version": "13.0.0",
                "advisories": ["CVE-2026-137940"],
                "fixed_in": ["13.1.0"],
                "owner": "manouchehr94-ux",
                "reviewed_at": "2026-12-22",
                "expires": "2027-01-09",
                "auto_renew": False,
                "reason": "Temporary fixture exception for Pillow 13.0.0 CVE-2026-137940.",
                "security_review": {"approved": True, "evidence": "No ImageMath usage; TIFF uploads rejected."},
            }
        ],
    }

    def _assert_pillow_exception_lifecycle(self, exc_path: Path):
        pillow_report = {
            "dependencies": [
                {
                    "name": "pillow",
                    "version": "13.0.0",
                    "vulns": [{"id": "CVE-2026-137940", "fix_versions": [], "aliases": ["GHSA-rr9w-vmjp-9cg9"]}],
                },
                {"name": "django", "version": "5.2.0", "vulns": []},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            rpt = Path(tmp) / "pip-audit.json"
            req = Path(tmp) / "production-lock.txt"
            req.write_text("pillow==13.0.0\n", encoding="utf-8")

            # 1. Passes on review date and on final valid date (2027-01-09)
            rpt.write_text(json.dumps(pillow_report), encoding="utf-8")
            for valid_day in ("2026-12-22", "2027-01-09"):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", valid_day])
                self.assertEqual(rc, 0, buf.getvalue())
                self.assertIn("gate passed", buf.getvalue())

            # 2. Fails if evaluated before reviewed_at (future reviewed_at)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", "2026-12-21"])
            self.assertEqual(rc, 1)
            self.assertIn("future reviewed_at", buf.getvalue())

            # 3. Fails immediately after expiry (2027-01-10)
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", "2027-01-10"])
            self.assertEqual(rc, 1)
            self.assertIn("EXPIRED exception", buf.getvalue())

            # 4. Fails if installed Pillow version differs (e.g. 13.0.1)
            diff_ver = copy.deepcopy(pillow_report)
            diff_ver["dependencies"][0]["version"] = "13.0.1"
            rpt.write_text(json.dumps(diff_ver), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", "2026-12-22"])
            self.assertEqual(rc, 1)
            self.assertIn("re-review", buf.getvalue())

            # 5. Fails if a second advisory appears on Pillow 13.0.0
            extra_cve = copy.deepcopy(pillow_report)
            extra_cve["dependencies"][0]["vulns"].append({"id": "CVE-2026-999999", "fix_versions": ["13.1.0"], "aliases": []})
            rpt.write_text(json.dumps(extra_cve), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", "2026-12-22"])
            self.assertEqual(rc, 1)
            self.assertIn("NEW advisory CVE-2026-999999", buf.getvalue())

            # 6. Fails once Pillow 13.1.0 fixes the CVE (STALE exception forces cleanup)
            fixed = {"dependencies": [{"name": "pillow", "version": "13.1.0", "vulns": []}]}
            rpt.write_text(json.dumps(fixed), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(exc_path), "--report", str(rpt), "--today", "2027-01-03"])
            self.assertEqual(rc, 1)
            self.assertIn("STALE exception", buf.getvalue())

    def test_well_formed_and_short_lived(self):
        d = json.loads((Path(A.__file__).parent / "audit_exceptions.json").read_text(encoding="utf-8"))
        today = datetime.date.today()
        for e in d["exceptions"]:
            for key in ("package", "version", "advisories", "owner", "reason", "reviewed_at", "expires", "fixed_in"):
                self.assertTrue(e.get(key), key)
            self.assertNotIn("TODO", e["owner"] + e["reason"])
            self.assertIs(e.get("auto_renew"), False)
            review = e.get("security_review") or {}
            self.assertIs(review.get("approved"), True)
            self.assertTrue(review.get("evidence"))
            reviewed_at = datetime.date.fromisoformat(e["reviewed_at"])
            expires = datetime.date.fromisoformat(e["expires"])
            self.assertLessEqual(reviewed_at, today, "reviewed_at must not be in the future")
            window_days = (expires - reviewed_at).days
            self.assertGreater(window_days, 0)
            self.assertLessEqual(window_days, A.MAX_EXCEPTION_DAYS)

    def test_pillow_exception_lifecycle_and_clean_post_upgrade_removal(self):
        """Fixture-backed lifecycle test (stays green after Pillow 13.1.0 upgrade removes the real exception)."""
        with tempfile.TemporaryDirectory() as tmp:
            exc_file = Path(tmp) / "audit_exceptions.json"
            exc_file.write_text(json.dumps(self.PILLOW_FIXTURE_EXC), encoding="utf-8")
            self._assert_pillow_exception_lifecycle(exc_file)

            # 7. After upgrading to Pillow 13.1.0 AND removing the exception, gate passes cleanly
            empty_exc = Path(tmp) / "audit_exceptions_cleared.json"
            empty_exc.write_text(json.dumps({"exceptions": []}), encoding="utf-8")
            rpt = Path(tmp) / "pip-audit-fixed.json"
            req = Path(tmp) / "production-lock.txt"
            req.write_text("pillow==13.1.0\n", encoding="utf-8")
            rpt.write_text(json.dumps({"dependencies": [{"name": "pillow", "version": "13.1.0", "vulns": []}]}), encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = A.main(["--requirements", str(req), "--exceptions", str(empty_exc), "--report", str(rpt), "--today", "2027-01-03"])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertIn("gate passed", buf.getvalue())

    def test_shipped_exceptions_file_behaves_fail_closed_in_current_state(self):
        """Exercise the real shipped audit_exceptions.json whether the temporary Pillow exception is active or already removed."""
        shipped_path = Path(A.__file__).parent / "audit_exceptions.json"
        shipped = json.loads(shipped_path.read_text(encoding="utf-8"))
        has_pillow_exc = any(
            e.get("package", "").lower() == "pillow" and "CVE-2026-137940" in e.get("advisories", [])
            for e in shipped.get("exceptions", [])
        )
        if has_pillow_exc:
            self._assert_pillow_exception_lifecycle(shipped_path)
        else:
            with tempfile.TemporaryDirectory() as tmp:
                rpt = Path(tmp) / "pip-audit.json"
                req = Path(tmp) / "production-lock.txt"
                req.write_text("pillow==13.1.0\n", encoding="utf-8")
                rpt.write_text(json.dumps({"dependencies": [{"name": "pillow", "version": "13.1.0", "vulns": []}]}), encoding="utf-8")
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = A.main(["--requirements", str(req), "--exceptions", str(shipped_path), "--report", str(rpt), "--today", "2027-01-03"])
                self.assertEqual(rc, 0, buf.getvalue())
                self.assertIn("gate passed", buf.getvalue())


class PillowNonReachabilityRegressionTests(unittest.TestCase):
    def test_repository_never_imports_or_calls_pil_imagemath(self):
        """CVE-2026-137940 is in PIL.ImageMath (_imagingmath.c DIV_I/MOD_I); ensure zero repo usage."""
        pattern = re.compile(r"\bImageMath\b|\b_imagingmath\b")
        offenders = []
        self_path = Path(__file__).resolve()
        for root_name in ("apps", "shop_core", "tools", "deploy"):
            root = REPO / root_name
            if not root.exists():
                continue
            for py_file in sorted(root.rglob("*.py")):
                if py_file.resolve() == self_path or "__pycache__" in py_file.parts:
                    continue
                text = py_file.read_text(encoding="utf-8", errors="replace")
                for lineno, line in enumerate(text.splitlines(), 1):
                    if pattern.search(line):
                        offenders.append(f"{py_file.relative_to(REPO)}:{lineno}: {line.strip()}")
        self.assertEqual(offenders, [], f"Unexpected PIL.ImageMath reference(s): {offenders}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
