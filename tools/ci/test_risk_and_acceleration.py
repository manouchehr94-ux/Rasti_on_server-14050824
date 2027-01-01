"""Comprehensive security, fail-closed, subprocess, and Operations Center compatibility tests
for the RastiSi CI/CD Safe Acceleration system.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CI_DIR = ROOT / "tools" / "ci"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(CI_DIR) not in sys.path:
    sys.path.insert(0, str(CI_DIR))

import change_policy  # noqa: E402
import risk_classifier  # noqa: E402
import test_gate  # noqa: E402
import verify_aggregate  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _init_temp_git_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "ci-test@rastisi.invalid")
    _git(repo, "config", "user.name", "CI Test")
    return repo


def _copy_policy_files(dest_dir: Path, include_classifier: bool = True) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    files = ["change_policy.py", "documentation_checks.py", "secret_scan.py", "secret_scan_allow.txt"]
    if include_classifier:
        files.append("risk_classifier.py")
    for fname in files:
        shutil.copy2(CI_DIR / fname, dest_dir / fname)


def _classify_in_memory(
    paths: list[str],
    *,
    old_contents: dict[str, str],
    new_contents: dict[str, str],
    repo_root: Path = ROOT,
    status: str = "M",
) -> risk_classifier.ClassificationResult:
    changes = tuple(change_policy.Change(status, p, "100644", "100644") for p in paths)

    def read_blob(rev: str, path: str) -> str:
        return old_contents[path] if rev == "BASE" else new_contents[path]

    return risk_classifier.classify_changes(
        changes,
        read_blob=read_blob,
        base_sha="BASE",
        head_sha="HEAD",
        repo_root=repo_root,
    )


def _run_classify_subprocess(
    repo: Path,
    trusted_dir: Path,
    event_name: str,
    event_payload: dict,
    extra_env: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], str]:
    """Run the EXACT `python3 -I -B "$trusted/change_policy.py" classify` command used in ci.yml."""
    out_file = trusted_dir / "github_output.txt"
    summary_file = trusted_dir / "github_summary.txt"
    event_file = trusted_dir / "event.json"
    out_file.write_text("", encoding="utf-8")
    summary_file.write_text("", encoding="utf-8")
    event_file.write_text(json.dumps(event_payload), encoding="utf-8")

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(trusted_dir),
        "GITHUB_EVENT_NAME": event_name,
        "GITHUB_EVENT_PATH": str(event_file),
        "GITHUB_OUTPUT": str(out_file),
        "GITHUB_STEP_SUMMARY": str(summary_file),
        "TEST_REF": _git(repo, "rev-parse", "HEAD"),
        "RELEASE_REF": "",
        "CI_REQUIRE_REHEARSAL": "",
        "CI_FORCE_FULL": "",
    }
    if extra_env:
        env.update(extra_env)

    proc = subprocess.run(
        [sys.executable, "-I", "-B", str(trusted_dir / "change_policy.py"), "classify"],
        cwd=str(repo),
        env=env,
        capture_output=True,
        text=True,
    )
    outputs: dict[str, str] = {}
    for line in out_file.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            outputs[k.strip()] = v.strip()
    return proc.returncode, outputs, proc.stdout + "\n" + proc.stderr


class SubprocessTrustedPolicyTests(unittest.TestCase):
    """P0 #2: Real `python3 -I -B "$trusted/change_policy.py" classify` subprocess tests on real Git repos."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rastisi-policy-it-"))
        self.addCleanup(lambda: shutil.rmtree(self.tmp, ignore_errors=True))
        self.repo = _init_temp_git_repo(self.tmp)

        # Seed a realistic minimal repo structure
        (self.repo / "README.md").write_text("# RastiSi\nInitial doc.\n", encoding="utf-8")

        (self.repo / "apps" / "ops_center" / "templates" / "ops_center").mkdir(parents=True)
        (self.repo / "apps" / "ops_center" / "templates" / "ops_center" / "release_history.html").write_text(
            '<div class="pa-pagehead"><div><h1>تاریخچه انتشارها</h1>'
            '<p class="pa-sub">گزارش وضعیت انتشارهای سیستم</p></div></div>\n'
            '<div class="pa-cardhead"><h2>فهرست نسخه‌ها</h2></div>\n'
            '<div class="pa-alert">هشدار امنیتی تایید مالک</div>\n'
            '<form method="post">{% csrf_token %}<button type="submit">تایید</button></form>\n',
            encoding="utf-8",
        )
        (self.repo / "apps" / "catalog" / "static" / "catalog").mkdir(parents=True)
        (self.repo / "apps" / "catalog" / "static" / "catalog" / "card.css").write_text(
            ".product-card { color: #222; padding: 8px; }\n",
            encoding="utf-8",
        )
        (self.repo / "apps" / "catalog" / "helpers.py").write_text(
            "def format_badge(name: str) -> str:\n    return name.strip()\n",
            encoding="utf-8",
        )
        (self.repo / "apps" / "catalog" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "apps" / "catalog" / "tests.py").write_text(
            "import unittest\nclass CatalogTests(unittest.TestCase):\n    def test_badge(self):\n        pass\n",
            encoding="utf-8",
        )
        (self.repo / "apps" / "ops_center" / "__init__.py").write_text("", encoding="utf-8")
        (self.repo / "apps" / "ops_center" / "tests.py").write_text(
            "import unittest\n"
            "class OpsAccessControlMatrixTests(unittest.TestCase):\n    def test_acl(self):\n        pass\n"
            "class OpsCenterSecurityRegressionTests(unittest.TestCase):\n    def test_sec(self):\n        pass\n"
            "class OwnerSshApprovalIntegrationTests(unittest.TestCase):\n    def test_ssh(self):\n        pass\n",
            encoding="utf-8",
        )
        (self.repo / "apps" / "billing").mkdir(parents=True)
        (self.repo / "apps" / "billing" / "service.py").write_text("AMOUNT = 100\n", encoding="utf-8")

        # Put trusted policy in base commit
        _copy_policy_files(self.repo / "tools" / "ci", include_classifier=True)
        _git(self.repo, "add", ".")
        _git(self.repo, "commit", "-m", "base commit")
        self.base_sha = _git(self.repo, "rev-parse", "HEAD")

    def _make_pr_merge(self, branch_name: str, mutate_fn) -> tuple[str, str, str]:
        """Create a feature branch, apply mutate_fn, commit, and create a real PR merge commit."""
        _git(self.repo, "checkout", "-B", branch_name, self.base_sha)
        mutate_fn(self.repo)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-m", f"change on {branch_name}")
        head_sha = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "--detach", self.base_sha)
        _git(self.repo, "merge", "--no-ff", "-m", f"Merge {branch_name}", head_sha)
        merge_sha = _git(self.repo, "rev-parse", "HEAD")
        return self.base_sha, head_sha, merge_sha

    def _pr_event(self, base_sha: str, head_sha: str) -> dict:
        return {
            "pull_request": {
                "base": {"ref": "main", "sha": base_sha},
                "head": {"sha": head_sha},
            }
        }

    def test_pr_merge_all_six_profiles_via_real_subprocess(self) -> None:
        trusted = self.tmp / "trusted-valid"
        _copy_policy_files(trusted, include_classifier=True)

        # 1. DOCS_ONLY
        base, head, _ = self._make_pr_merge(
            "pr-docs",
            lambda r: (r / "README.md").write_text("# RastiSi\nUpdated doc.\n", encoding="utf-8"),
        )
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "docs")
        self.assertEqual(out["profile"], "DOCS_ONLY")

        # 2. TEXT_ONLY (reviewed heading in release_history.html)
        base, head, _ = self._make_pr_merge(
            "pr-text",
            lambda r: (r / "apps/ops_center/templates/ops_center/release_history.html").write_text(
                '<div class="pa-pagehead"><div><h1>تاریخچه به‌روزرسانی‌ها</h1>'
                '<p class="pa-sub">گزارش وضعیت انتشارهای سیستم</p></div></div>\n'
                '<div class="pa-cardhead"><h2>فهرست نسخه‌ها</h2></div>\n'
                '<div class="pa-alert">هشدار امنیتی تایید مالک</div>\n'
                '<form method="post">{% csrf_token %}<button type="submit">تایید</button></form>\n',
                encoding="utf-8",
            ),
        )
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "text_only")
        self.assertEqual(out["profile"], "TEXT_ONLY")
        self.assertIn("apps.ops_center", out["selected_labels"])

        # 3. Even apparently cosmetic CSS requires FULL
        base, head, _ = self._make_pr_merge(
            "pr-ui",
            lambda r: (r / "apps/catalog/static/catalog/card.css").write_text(
                ".product-card { color: #333; padding: 12px; }\n",
                encoding="utf-8",
            ),
        )
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "full")
        self.assertEqual(out["profile"], "FULL")

        # 4. SCOPED_FAST (isolated pure helper in non-sensitive app)
        base, head, _ = self._make_pr_merge(
            "pr-scoped",
            lambda r: (r / "apps/catalog/helpers.py").write_text(
                "def format_badge(name: str) -> str:\n    return name.strip().title()\n",
                encoding="utf-8",
            ),
        )
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "scoped_fast")
        self.assertEqual(out["profile"], "SCOPED_FAST")
        self.assertIn("apps.catalog", out["selected_labels"])

        # 5. STANDARD (many non-sensitive apps touched -> escalates beyond SCOPED_FAST cap to STANDARD)
        def _mutate_many_apps(r: Path) -> None:
            for app in ("catalog", "cart", "content", "blog", "engagement"):
                d = r / "apps" / app
                d.mkdir(parents=True, exist_ok=True)
                (d / "__init__.py").write_text("", encoding="utf-8")
                (d / "label_util.py").write_text(f"LABEL = '{app}'\n", encoding="utf-8")

        base, head, _ = self._make_pr_merge("pr-standard", _mutate_many_apps)
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "standard")
        self.assertEqual(out["profile"], "STANDARD")

        # 6. FULL (billing change)
        base, head, _ = self._make_pr_merge(
            "pr-full",
            lambda r: (r / "apps/billing/service.py").write_text("AMOUNT = 200\n", encoding="utf-8"),
        )
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "pull_request", self._pr_event(base, head))
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "full")
        self.assertEqual(out["profile"], "FULL")

    def test_main_branch_push_classification(self) -> None:
        trusted = self.tmp / "trusted-push"
        _copy_policy_files(trusted, include_classifier=True)
        _git(self.repo, "checkout", "main")
        (self.repo / "apps/catalog/helpers.py").write_text(
            "def format_badge(name: str) -> str:\n    return name.strip().upper()\n",
            encoding="utf-8",
        )
        _git(self.repo, "add", "apps/catalog/helpers.py")
        _git(self.repo, "commit", "-m", "main push helper")
        after_sha = _git(self.repo, "rev-parse", "HEAD")

        event = {"ref": "refs/heads/main", "before": self.base_sha, "after": after_sha}
        rc, out, log = _run_classify_subprocess(self.repo, trusted, "push", event)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "scoped_fast")
        self.assertEqual(out["profile"], "SCOPED_FAST")

    def test_missing_empty_and_corrupted_classifier_snapshots_fail_closed_to_full(self) -> None:
        base, head, _ = self._make_pr_merge(
            "pr-transition",
            lambda r: (r / "apps/catalog/helpers.py").write_text(
                "def format_badge(name: str) -> str:\n    return name.strip().lower()\n",
                encoding="utf-8",
            ),
        )
        event = self._pr_event(base, head)

        # Case A: Missing risk_classifier.py (initial transition from old base policy)
        trusted_missing = self.tmp / "trusted-missing"
        _copy_policy_files(trusted_missing, include_classifier=False)
        rc, out, log = _run_classify_subprocess(self.repo, trusted_missing, "pull_request", event)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "full")
        self.assertEqual(out["profile"], "FULL")

        # Case B: Empty risk_classifier.py
        trusted_empty = self.tmp / "trusted-empty"
        _copy_policy_files(trusted_empty, include_classifier=False)
        (trusted_empty / "risk_classifier.py").write_text("", encoding="utf-8")
        rc, out, log = _run_classify_subprocess(self.repo, trusted_empty, "pull_request", event)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "full")
        self.assertEqual(out["profile"], "FULL")

        # Case C: Corrupted syntax in risk_classifier.py
        trusted_corrupt = self.tmp / "trusted-corrupt"
        _copy_policy_files(trusted_corrupt, include_classifier=False)
        (trusted_corrupt / "risk_classifier.py").write_text("def broken(:\n", encoding="utf-8")
        rc, out, log = _run_classify_subprocess(self.repo, trusted_corrupt, "pull_request", event)
        self.assertEqual(rc, 0, log)
        self.assertEqual(out["route"], "full")
        self.assertEqual(out["profile"], "FULL")

    def test_nightly_manual_and_force_full_always_select_full(self) -> None:
        trusted = self.tmp / "trusted-events"
        _copy_policy_files(trusted, include_classifier=True)
        base, head, _ = self._make_pr_merge(
            "pr-docs-force",
            lambda r: (r / "README.md").write_text("# RastiSi\nForce full test.\n", encoding="utf-8"),
        )
        for ev_name, payload, extra in [
            ("schedule", {}, {}),
            ("workflow_dispatch", {}, {}),
            ("pull_request", self._pr_event(base, head), {"CI_FORCE_FULL": "true"}),
            ("pull_request", self._pr_event(base, head), {"RELEASE_REF": head}),
        ]:
            with self.subTest(ev_name=ev_name, extra=extra):
                rc, out, log = _run_classify_subprocess(self.repo, trusted, ev_name, payload, extra)
                self.assertEqual(rc, 0, log)
                self.assertEqual(out["route"], "full")
                self.assertEqual(out["profile"], "FULL")


class StrictFailClosedClassifierTests(unittest.TestCase):
    """P0 #3: Fail-closed classification for JS, CSS, Django templates, Python, and dependency graphs."""

    def test_javascript_changes_always_escalate_to_full(self) -> None:
        old_js = "console.log('a');\n"
        new_js = "console.log('b');\n"
        for path in (
            "apps/catalog/static/catalog/widget.js",
            "apps/portal/static/portal/js/ops-owner-webauthn.js",
            "apps/storefront_builder/static/builder.mjs",
        ):
            res = _classify_in_memory([path], old_contents={path: old_js}, new_contents={path: new_js})
            self.assertEqual(res.profile, "FULL", path)

    def test_ops_center_release_history_strict_reviewed_regions(self) -> None:
        path = "apps/ops_center/templates/ops_center/release_history.html"
        base_html = (
            '<div class="pa-pagehead"><div><h1>تاریخچه انتشارها</h1>'
            '<p class="pa-sub">مشاهده گزارش‌ها</p></div></div>\n'
            '<div class="pa-cardhead"><h2>نسخه‌های قبلی</h2></div>\n'
            '<div class="pa-alert">هشدار تایید مالک</div>\n'
            '<button type="submit">تایید انتشار</button>\n'
        )
        # Allowed: reviewed h1 literal text change
        ok_html = base_html.replace("تاریخچه انتشارها", "تاریخچه کامل انتشارها")
        res_ok = _classify_in_memory([path], old_contents={path: base_html}, new_contents={path: ok_html})
        self.assertEqual(res_ok.profile, "TEXT_ONLY")

        # Forbidden: unreviewed security alert text
        bad_alert = base_html.replace("هشدار تایید مالک", "تایید ساده")
        res_alert = _classify_in_memory([path], old_contents={path: base_html}, new_contents={path: bad_alert})
        self.assertEqual(res_alert.profile, "FULL")

        # Forbidden: button label change
        bad_btn = base_html.replace("تایید انتشار", "اجرا")
        res_btn = _classify_in_memory([path], old_contents={path: base_html}, new_contents={path: bad_btn})
        self.assertEqual(res_btn.profile, "FULL")

    def test_template_conditional_or_form_change_always_escalates_to_full(self) -> None:
        path = "apps/catalog/templates/catalog/product_detail.html"
        old_html = "<div><h1>Product</h1></div>\n"
        for new_html in (
            "<div>{% if user.is_staff %}<h1>Product</h1>{% endif %}</div>\n",
            "<div><form method='post'><button>Buy</button></form></div>\n",
            "<div data-action='submit'><h1>Product</h1></div>\n",
        ):
            res = _classify_in_memory([path], old_contents={path: old_html}, new_contents={path: new_html})
            self.assertEqual(res.profile, "FULL")

    def test_css_deceptive_or_security_selector_escalates_to_full(self) -> None:
        path = "apps/catalog/static/catalog/theme.css"
        old_css = ".card { color: #111; }\n"
        for bad_css in (
            ".card { display: none; }\n",
            ".card { opacity: 0; }\n",
            ".card::after { content: 'Approved'; }\n",
            ".alert-warning { color: #222; }\n",
            ".owner-approval-btn { color: #222; }\n",
            ".card { background: url(https://evil.invalid/x.png); }\n",
            ".card { \\64isplay: none; }\n",
        ):
            res = _classify_in_memory([path], old_contents={path: old_css}, new_contents={path: bad_css})
            self.assertEqual(res.profile, "FULL", bad_css)

        good_css = ".card { color: #222; border-radius: 6px; }\n"
        res_good = _classify_in_memory([path], old_contents={path: old_css}, new_contents={path: good_css})
        self.assertEqual(res_good.profile, "FULL")

    def test_css_cascade_and_mixed_text_changes_always_require_full(self) -> None:
        path = "apps/catalog/static/catalog/cards.css"
        old = (
            ".product-card {color:#000; background-color:#fff;}\n"
            ".product-card .product-label {color:#000;}\n"
        )
        cases = (
            ".product-card {color:#fff; background-color:#000;}\n"
            ".product-card .product-label {color:#000;}\n",
            ".product-card {color:#111;}\n",
            ".product-card {color:#111; background-color:#fff;}\n"
            ".product-label {color:#fff; background-color:#111;}\n",
            ".product-card {border-radius:6px;}\n",
        )
        for css in cases:
            with self.subTest(css=css):
                self.assertFalse(risk_classifier.verify_css_ui_only(old, css)[0])
                result = _classify_in_memory([path], old_contents={path: old}, new_contents={path: css})
                self.assertEqual((result.profile, result.route), ("FULL", "full"))
                self.assertIn("CSS requires FULL", result.reason)
                self.assertFalse(result.selected_labels)

        # Added/deleted CSS and uppercase extensions must not take a scoped path.
        for status, old_mode, new_mode, filename in (
            ("A", "000000", "100644", path),
            ("D", "100644", "000000", path),
            ("M", "100644", "100644", path.upper()),
        ):
            with self.subTest(status=status, filename=filename):
                result = risk_classifier.classify_changes(
                    (change_policy.Change(status, filename, old_mode, new_mode),),
                    read_blob=lambda *_: self.fail("CSS must fail closed without reading blobs"),
                    base_sha="BASE", head_sha="HEAD", repo_root=ROOT,
                )
                self.assertEqual((result.profile, result.route), ("FULL", "full"))

        template = "apps/ops_center/templates/ops_center/release_history.html"
        old_html = '<div class="pa-pagehead"><h1>Old heading</h1></div>'
        new_html = old_html.replace("Old heading", "New heading")
        result = _classify_in_memory(
            [path, template],
            old_contents={path: old, template: old_html},
            new_contents={path: cases[0], template: new_html},
        )
        self.assertEqual((result.profile, result.route), ("FULL", "full"))

    def test_python_sensitive_primitives_and_dynamic_imports_escalate_to_full(self) -> None:
        path = "apps/catalog/helpers.py"
        old_py = "def helper(x):\n    return x + 1\n"
        for bad_py in (
            "from django.views.decorators.csrf import csrf_exempt\n",
            "import importlib\nmod = importlib.import_module('apps.billing')\n",
            "def helper(user):\n    return user.has_perm('ops.approve')\n",
            "def helper(req):\n    return req.session['owner_grant']\n",
        ):
            res = _classify_in_memory([path], old_contents={path: old_py}, new_contents={path: bad_py})
            self.assertEqual(res.profile, "FULL", bad_py)

    def test_dependency_graph_includes_shop_core_and_fails_closed_on_syntax_error(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-depgraph-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        (tmp / "apps" / "catalog").mkdir(parents=True)
        (tmp / "shop_core").mkdir(parents=True)
        (tmp / "apps" / "catalog" / "util.py").write_text("X = 1\n", encoding="utf-8")
        # shop_core imports apps.catalog -> changing apps.catalog must escalate to FULL!
        (tmp / "shop_core" / "bridge.py").write_text("from apps.catalog import util\n", encoding="utf-8")

        res = _classify_in_memory(
            ["apps/catalog/util.py"],
            old_contents={"apps/catalog/util.py": "X = 1\n"},
            new_contents={"apps/catalog/util.py": "X = 2\n"},
            repo_root=tmp,
        )
        self.assertEqual(res.profile, "FULL")

        # Syntax error in any Python file in the repo fails closed to FULL
        (tmp / "shop_core" / "bridge.py").write_text("def broken(:\n", encoding="utf-8")
        res_err = _classify_in_memory(
            ["apps/catalog/util.py"],
            old_contents={"apps/catalog/util.py": "X = 1\n"},
            new_contents={"apps/catalog/util.py": "X = 2\n"},
            repo_root=tmp,
        )
        self.assertEqual(res_err.profile, "FULL")


class OperationsCenterCompatibilityTests(unittest.TestCase):
    """P0 #1: Genuine integration test feeding complete new ci.yml evidence into real Ops Center consumer."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings")
        import django

        django.setup()
        from apps.ops_center.models import OpsAutomationConfig, ReleaseCandidate
        from apps.ops_center.services import ci_integration, engine_adapter

        cls.ReleaseCandidate = ReleaseCandidate
        cls.OpsAutomationConfig = OpsAutomationConfig
        cls.ci_integration = ci_integration
        cls.engine_adapter = engine_adapter

    def _build_full_ci_jobs(self, *, run_id: str = "49800000001", run_attempt: int = 1) -> list[dict]:
        """Build the exact GitHub Actions job list emitted by .github/workflows/ci.yml on a FULL release run."""
        workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
        prefix = self.ci_integration.CI_JOB_PREFIX
        jobs: list[dict] = []
        for job_id, job_cfg in workflow["jobs"].items():
            name = job_cfg["name"]
            if job_id == "tests-tenant-shard":
                for shard in job_cfg["strategy"]["matrix"]["shard"]:
                    jobs.append(
                        {
                            "name": prefix + name.replace("${{ matrix.shard }}", shard),
                            "status": "completed",
                            "conclusion": "success",
                            "run_id": run_id,
                            "run_attempt": run_attempt,
                        }
                    )
            else:
                jobs.append(
                    {
                        "name": prefix + name,
                        "status": "completed",
                        "conclusion": "success",
                        "run_id": run_id,
                        "run_attempt": run_attempt,
                    }
                )
        return jobs

    def _build_evidence_payload(self, jobs: list[dict], *, run_id: str = "49800000001", run_attempt: int = 1) -> dict:
        source_sha = "db65b2a986bb62e10e88c86b03715f7484a6177c"
        target_sha = "e49def72c71129da5eff5c78876c5f3a3186d8f9"
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        mig_report = {
            "from_sha": source_sha,
            "to_sha": target_sha,
            "level": "NONE",
            "new_migrations": [],
            "rollback_safe": True,
        }
        payload = {
            "schema_version": 1,
            "target_sha": target_sha,
            "source_sha": source_sha,
            "workflow": "Release candidate",
            "workflow_path": ".github/workflows/release-candidate.yml",
            "run_id": run_id,
            "run_attempt": run_attempt,
            "run_url": f"https://github.com/manouchehr94-ux/Rasti_on_server-14050824/actions/runs/{run_id}",
            "status": "completed",
            "conclusion": "success",
            "completed_at": now_iso,
            "artifact_sha256": "a" * 64,
            "migration_report": mig_report,
            "jobs": jobs,
        }
        payload["evidence_sha256"] = self.ci_integration.compute_evidence_sha256(payload)
        return payload

    def test_full_ci_workflow_passes_real_ops_center_consumer_with_zero_skipped_jobs(self) -> None:
        jobs = self._build_full_ci_jobs()
        self.assertEqual(len(jobs), 21, "FULL CI must emit 21 jobs (including 6 tenant shards and native Windows QA) and 0 skipped jobs")
        self.assertIn(self.ci_integration.CI_JOB_PREFIX + "Native Windows PowerShell QA", {j["name"] for j in jobs})
        payload = self._build_evidence_payload(jobs)
        result = self.ci_integration.verify_ci_evidence_payload(
            payload,
            expected_target_sha=payload["target_sha"],
            expected_source_sha=payload["source_sha"],
            expected_artifact_sha256=payload["artifact_sha256"],
            require_hmac=False,
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["ci_status"], self.ReleaseCandidate.CI_VERIFIED)
        self.assertEqual(result["jobs_passed"], 21)
        self.assertEqual(result["jobs_total"], 21)
        self.assertEqual(result["jobs_passed"], result["jobs_total"])

        # Verify engine_adapter.evaluate_release_gates accepts this exact candidate for ci_green
        cand = self.ReleaseCandidate(
            source_sha=payload["source_sha"],
            target_sha=payload["target_sha"],
            artifact_sha256=payload["artifact_sha256"],
            ci_status=result["ci_status"],
            ci_jobs_passed=result["jobs_passed"],
            ci_jobs_total=result["jobs_total"],
            ci_source="github_api",
            ci_verified_at=datetime.datetime.now(datetime.timezone.utc),
            ci_run_id=payload["run_id"],
            ci_run_url=payload["run_url"],
            migration_level="NONE",
        )
        cand.pk = 1
        with patch.object(self.engine_adapter.ReleaseApprovalRecord.objects, "filter") as mock_filter:
            mock_filter.return_value.order_by.return_value.first.return_value = None
            gates = self.engine_adapter.evaluate_release_gates(cand, config=self.OpsAutomationConfig(), enforce_production_strict=True)
        ci_gate = next(g for g in gates["gates"] if g["key"] == "ci_green")
        self.assertTrue(ci_gate["ok"], ci_gate)
        self.assertEqual(ci_gate["status"], "verified", ci_gate)

    def test_scoped_pr_or_skipped_shard_is_rejected_by_real_ops_center_consumer(self) -> None:
        # 1. Scoped PR: tenant/postgres/migrations/rehearsal skipped -> rejected
        scoped_jobs = self._build_full_ci_jobs()
        for j in scoped_jobs:
            if any(k in j["name"] for k in ("tenant", "PostgreSQL", "Migrations", "rehearsal")):
                j["conclusion"] = "skipped"
        scoped_payload = self._build_evidence_payload(scoped_jobs)
        scoped_res = self.ci_integration.verify_ci_evidence_payload(
            scoped_payload,
            expected_target_sha=scoped_payload["target_sha"],
            expected_source_sha=scoped_payload["source_sha"],
            expected_artifact_sha256=scoped_payload["artifact_sha256"],
            require_hmac=False,
        )
        self.assertFalse(scoped_res["ok"])
        self.assertEqual(scoped_res["ci_status"], self.ReleaseCandidate.CI_FAILED)

        # 2. Single skipped tenant shard -> jobs_passed < jobs_total -> engine_adapter ci_green fails
        one_skipped = self._build_full_ci_jobs()
        for j in one_skipped:
            if "tenant_storefront_3" in j["name"]:
                j["conclusion"] = "skipped"
        skip_payload = self._build_evidence_payload(one_skipped)
        skip_res = self.ci_integration.verify_ci_evidence_payload(
            skip_payload,
            expected_target_sha=skip_payload["target_sha"],
            expected_source_sha=skip_payload["source_sha"],
            expected_artifact_sha256=skip_payload["artifact_sha256"],
            require_hmac=False,
        )
        self.assertEqual(skip_res["jobs_passed"], 20)
        self.assertEqual(skip_res["jobs_total"], 21)
        cand = self.ReleaseCandidate(
            source_sha=skip_payload["source_sha"],
            target_sha=skip_payload["target_sha"],
            artifact_sha256=skip_payload["artifact_sha256"],
            ci_status=skip_res["ci_status"],
            ci_jobs_passed=skip_res["jobs_passed"],
            ci_jobs_total=skip_res["jobs_total"],
            ci_source="github_api",
            ci_verified_at=datetime.datetime.now(datetime.timezone.utc),
            ci_run_id=skip_payload["run_id"],
            migration_level="NONE",
        )
        cand.pk = 1
        with patch.object(self.engine_adapter.ReleaseApprovalRecord.objects, "filter") as mock_filter:
            mock_filter.return_value.order_by.return_value.first.return_value = None
            gates = self.engine_adapter.evaluate_release_gates(cand, config=self.OpsAutomationConfig(), enforce_production_strict=True)
        ci_gate = next(g for g in gates["gates"] if g["key"] == "ci_green")
        self.assertFalse(ci_gate["ok"], ci_gate)

        # 3. Mixed run_attempt rejected
        mixed_jobs = self._build_full_ci_jobs()
        mixed_jobs[0]["run_attempt"] = 2
        mixed_payload = self._build_evidence_payload(mixed_jobs)
        mixed_res = self.ci_integration.verify_ci_evidence_payload(
            mixed_payload,
            expected_target_sha=mixed_payload["target_sha"],
            expected_source_sha=mixed_payload["source_sha"],
            expected_artifact_sha256=mixed_payload["artifact_sha256"],
            require_hmac=False,
        )
        self.assertFalse(mixed_res["ok"])
        self.assertEqual(mixed_res["ci_status"], self.ReleaseCandidate.CI_FAILED)


class TestingPolicyAndReceiptIntegrityTests(unittest.TestCase):
    """P0 #4 & P1 #6/#7: Parent-tier shard policies, trusted thresholds, receipt binding, workflow checks."""

    def test_parent_tier_expiry_and_shard_mapped_stale_detection(self) -> None:
        today = datetime.date(2026, 12, 16)
        tid = "apps.stores.tests.StoreTests.test_sample"
        reg = {
            "entries": [
                {
                    "id": tid,
                    "tiers": ["tenant"],
                    "kind": "bug",
                    "owner": "dev",
                    "expires": "2026-12-10",
                    "root_cause": "example",
                    "expected_failure_sha256": ["abc"],
                }
            ]
        }
        # Expired parent-tier entry fails even on a sibling shard
        probs_sibling, _ = test_gate.judge(
            set(), reg, "tenant_dashboard", today, parent_tier="tenant", resolved_labels=["apps.dashboard"]
        )
        self.assertTrue(any("EXPIRED known failure" in p for p in probs_sibling))
        self.assertFalse(any("STALE registry entry" in p for p in probs_sibling))

        # Stale parent-tier entry fails on the exact owning shard
        probs_owner, _ = test_gate.judge(
            set(),
            reg,
            "tenant_commerce",
            datetime.date(2026, 12, 5),
            parent_tier="tenant",
            resolved_labels=["apps.stores", "apps.customers", "apps.catalog", "apps.cart"],
        )
        self.assertTrue(any("STALE registry entry" in p for p in probs_owner))

        # Expired flaky entry on parent tier fails
        flaky_reg = {
            "entries": [
                {
                    "id": tid,
                    "tiers": ["tenant"],
                    "owner": "dev",
                    "reason": "timing",
                    "expires": "2026-12-10",
                    "expected_failure_sha256": ["abc"],
                }
            ]
        }
        _, _, flaky_probs = test_gate.split_flaky(
            set(), flaky_reg, "tenant_commerce", today, parent_tier="tenant", resolved_labels=["apps.stores"]
        )
        self.assertTrue(any("EXPIRED flaky-test entry" in p for p in flaky_probs))

    def test_verify_aggregate_enforces_trusted_tiers_and_receipt_identity(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-agg-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        sha = "e49def72c71129da5eff5c78876c5f3a3186d8f9"
        sec_ids = [f"apps.portal.tests.SecTests.test_{i}" for i in range(655)]
        fin_ids = [f"apps.billing.tests.FinTests.test_{i}" for i in range(2293)]
        sec_labels_sha = test_gate.sha256_lines(["apps.portal.tests.test_owner_otp"])
        fin_labels_sha = test_gate.sha256_lines(["apps.billing"])

        manifest = {
            "target_sha": sha,
            "run_id": "100",
            "run_attempt": "1",
            "shards": {
                "security_pg": {
                    "database": "postgresql+redis",
                    "labels": ["apps.portal.tests.test_owner_otp"],
                    "labels_count": 1,
                    "discovered_labels_sha256": sec_labels_sha,
                    "expected_count": len(sec_ids),
                    "expected_tests_sha256": test_gate.sha256_lines(sorted(sec_ids)),
                    "expected_test_ids": sorted(sec_ids),
                },
                "finance_pg": {
                    "database": "postgresql+redis",
                    "labels": ["apps.billing"],
                    "labels_count": 1,
                    "discovered_labels_sha256": fin_labels_sha,
                    "expected_count": len(fin_ids),
                    "expected_tests_sha256": test_gate.sha256_lines(sorted(fin_ids)),
                    "expected_test_ids": sorted(fin_ids),
                },
            },
        }
        manifest_dir = tmp / "manifest"
        manifest_dir.mkdir()
        manifest_path = manifest_dir / "expected-tests-manifest.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

        def write_receipt(
            shard: str,
            ids: list[str],
            min_t: int,
            *,
            labels_sha: str,
            labels_count: int = 1,
            skipped_tests: list[dict] | None = None,
            executed_override: int | None = None,
            target_sha=sha,
            run_id="100",
            attempt="1",
            database="postgresql+redis",
        ) -> None:
            sorted_ids = sorted(ids)
            sk = skipped_tests or []
            ran = len(ids)
            executed = (ran - len(sk)) if executed_override is None else executed_override
            (tmp / f"{shard}.json").write_text(
                json.dumps(
                    {
                        "tier": shard,
                        "database": database,
                        "ran": ran,
                        "executed": executed,
                        "skipped": len(sk),
                        "unauthorized_skipped": 0,
                        "skipped_tests": sk,
                        "min_tests": min_t,
                        "labels_count": labels_count,
                        "discovered_labels_sha256": labels_sha,
                        "expected_count": len(sorted_ids),
                        "expected_tests_sha256": test_gate.sha256_lines(sorted_ids),
                        "executed_ids_count": len(sorted_ids),
                        "executed_tests_sha256": test_gate.sha256_lines(sorted_ids),
                        "executed_test_ids": sorted_ids,
                        "missing_test_ids": [],
                        "unexpected_test_ids": [],
                        "duplicate_test_ids": [],
                        "target_sha": target_sha,
                        "run_id": run_id,
                        "run_attempt": attempt,
                        "passed": True,
                        "problems": [],
                    }
                ),
                encoding="utf-8",
            )

        write_receipt("security_pg", sec_ids, 615, labels_sha=sec_labels_sha)
        write_receipt("finance_pg", fin_ids, 2150, labels_sha=fin_labels_sha)

        trusted_min, trusted_db, agg_min, thr_err = verify_aggregate.load_trusted_thresholds(
            CI_DIR / "tiers.json", ["security_pg", "finance_pg"], shard_group="postgres"
        )
        self.assertEqual(thr_err, [])
        expected_shards, man_err = verify_aggregate.load_expected_manifest(
            manifest_path, ["security_pg", "finance_pg"],
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertEqual(man_err, [])

        ok, errs, _ = verify_aggregate.verify_shard_receipts(
            tmp,
            ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min,
            trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db,
            expected_shards=expected_shards,
            expected_sha=sha,
            expected_run_id="100",
            expected_run_attempt="1",
        )
        self.assertTrue(ok, errs)

        # 1. All-skipped receipt -> REJECTED!
        all_sk = [{"id": tid, "reason": "needs PostgreSQL", "category": "postgresql_required", "authorized": True} for tid in sec_ids]
        write_receipt("security_pg", sec_ids, 615, labels_sha=sec_labels_sha, skipped_tests=all_sk)
        ok_sk, errs_sk, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_sk)
        self.assertTrue(any("zero non-skipped executed tests" in e for e in errs_sk), errs_sk)

        # 2. PostgreSQL skip on postgresql+redis tier -> REJECTED even if receipt claims unauthorized_skipped=0!
        pg_sk = [{"id": sec_ids[0], "reason": "needs PostgreSQL row locks", "category": "postgresql_required", "authorized": True}]
        write_receipt("security_pg", sec_ids, 615, labels_sha=sec_labels_sha, skipped_tests=pg_sk)
        ok_pgsk, errs_pgsk, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_pgsk)
        self.assertTrue(any("UNAUTHORIZED skip" in e for e in errs_pgsk), errs_pgsk)

        # 3. Valid hex format discovered_labels_sha256 that does NOT match independently discovered manifest -> REJECTED!
        wrong_sha = hashlib.sha256(b"bogus-labels").hexdigest()
        write_receipt("security_pg", sec_ids, 615, labels_sha=wrong_sha)
        ok_lsha, errs_lsha, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_lsha)
        self.assertTrue(any("independently discovered" in e for e in errs_lsha), errs_lsha)

        # 4. Cross-shard duplicate test ID -> REJECTED!
        write_receipt("security_pg", sec_ids, 615, labels_sha=sec_labels_sha)
        dup_fin = [sec_ids[0]] + fin_ids[1:]
        write_receipt("finance_pg", dup_fin, 2150, labels_sha=fin_labels_sha)
        ok_dup, errs_dup, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_dup)
        self.assertTrue(any("duplicate test identities across sibling shards" in e for e in errs_dup), errs_dup)

        # Restore finance_pg and check tampered min_tests and target_sha
        write_receipt("finance_pg", fin_ids, 2150, labels_sha=fin_labels_sha)
        write_receipt("security_pg", sec_ids[:10], 5, labels_sha=sec_labels_sha)
        ok_bad, errs_bad, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_bad)
        self.assertTrue(any("trusted min_tests" in e for e in errs_bad))

        write_receipt("security_pg", sec_ids, 615, labels_sha=sec_labels_sha, target_sha="0" * 40)
        ok_sha, errs_sha, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["security_pg", "finance_pg"],
            aggregate_min_tests=agg_min, trusted_per_shard_min=trusted_min,
            trusted_per_shard_db=trusted_db, expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="100", expected_run_attempt="1",
        )
        self.assertFalse(ok_sha)
        self.assertTrue(any("target_sha" in e for e in errs_sha))

    def test_execution_integrity_rejects_all_skipped_unauthorized_skips_missing_and_duplicates(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-exec-int-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        tiers_f = tmp / "tiers.json"
        reg_f = tmp / "reg.json"
        exp_f = tmp / "expected.json"
        out_f = tmp / "out.txt"
        sum_f = tmp / "summary.json"
        tiers_f.write_text(json.dumps({
            "fast": {"database": "sqlite", "labels": ["apps.blog"], "min_tests": 2},
            "security_pg": {"database": "postgresql+redis", "labels": ["apps.portal"], "min_tests": 2},
        }), encoding="utf-8")
        reg_f.write_text(json.dumps({"entries": []}), encoding="utf-8")
        expected_ids = [
            "apps.blog.tests.BlogTests.test_one",
            "apps.blog.tests.BlogTests.test_two",
            "apps.blog.tests.BlogTests.test_three",
        ]
        exp_f.write_text(json.dumps(expected_ids), encoding="utf-8")

        def run_gate(text: str, tier: str = "fast", extra_args: list[str] | None = None) -> tuple[int, str]:
            out_f.write_text(text, encoding="utf-8")
            cmd = [
                sys.executable, str(CI_DIR / "test_gate.py"),
                "--tier", tier,
                "--tiers", str(tiers_f),
                "--registry", str(reg_f),
                "--from-file", str(out_f),
                "--expected-ids-file", str(exp_f),
                "--summary-json", str(sum_f),
                "--today", "2026-12-16",
            ] + (extra_args or [])
            proc = subprocess.run(cmd, capture_output=True, text=True)
            return proc.returncode, proc.stdout + proc.stderr

        # 1. All-skipped run -> REJECTED
        all_skipped_log = (
            "test_one (apps.blog.tests.BlogTests.test_one) ... skipped 'needs PostgreSQL row locks'\n"
            "test_two (apps.blog.tests.BlogTests.test_two) ... skipped 'needs PostgreSQL row locks'\n"
            "test_three (apps.blog.tests.BlogTests.test_three) ... skipped 'needs PostgreSQL row locks'\n"
            "----------------------------------------------------------------------\n"
            "Ran 3 tests in 0.001s\n\nOK (skipped=3)\n"
        )
        rc, out = run_gate(all_skipped_log)
        self.assertEqual(rc, 1, out)
        self.assertIn("all tests were skipped", out)

        # 2. Unauthorized skip on SQLite -> REJECTED
        unauth_skip_log = (
            "test_one (apps.blog.tests.BlogTests.test_one) ... ok\n"
            "test_two (apps.blog.tests.BlogTests.test_two) ... ok\n"
            "test_three (apps.blog.tests.BlogTests.test_three) ... skipped 'temporarily broken todo'\n"
            "----------------------------------------------------------------------\n"
            "Ran 3 tests in 0.010s\n\nOK (skipped=1)\n"
        )
        rc, out = run_gate(unauth_skip_log)
        self.assertEqual(rc, 1, out)
        self.assertIn("UNAUTHORIZED SKIP", out)

        # 3. Legitimate PostgreSQL skip on SQLite -> PRESERVED (passes!)
        legit_sqlite_skip_log = (
            "test_one (apps.blog.tests.BlogTests.test_one) ... ok\n"
            "test_two (apps.blog.tests.BlogTests.test_two) ... ok\n"
            "test_three (apps.blog.tests.BlogTests.test_three) ... skipped 'needs PostgreSQL row locks'\n"
            "----------------------------------------------------------------------\n"
            "Ran 3 tests in 0.010s\n\nOK (skipped=1)\n"
        )
        rc, out = run_gate(legit_sqlite_skip_log, tier="fast")
        self.assertEqual(rc, 0, out)
        self.assertIn("gate passed", out)

        # 4. Same PostgreSQL skip on postgresql+redis tier -> REJECTED!
        rc, out = run_gate(legit_sqlite_skip_log, tier="security_pg")
        self.assertEqual(rc, 1, out)
        self.assertIn("forbidden_pg_skip_on_postgres_tier", out)

        # 5. Missing expected test identity -> REJECTED!
        missing_id_log = (
            "test_one (apps.blog.tests.BlogTests.test_one) ... ok\n"
            "test_two (apps.blog.tests.BlogTests.test_two) ... ok\n"
            "----------------------------------------------------------------------\n"
            "Ran 2 tests in 0.010s\n\nOK\n"
        )
        rc, out = run_gate(missing_id_log)
        self.assertEqual(rc, 1, out)
        self.assertIn("missing 1 expected test identities", out)

        # 6. Duplicate test execution -> REJECTED!
        dup_id_log = (
            "test_one (apps.blog.tests.BlogTests.test_one) ... ok\n"
            "test_one (apps.blog.tests.BlogTests.test_one) ... ok\n"
            "test_two (apps.blog.tests.BlogTests.test_two) ... ok\n"
            "test_three (apps.blog.tests.BlogTests.test_three) ... ok\n"
            "----------------------------------------------------------------------\n"
            "Ran 4 tests in 0.010s\n\nOK\n"
        )
        rc, out = run_gate(dup_id_log)
        self.assertEqual(rc, 1, out)
        self.assertIn("duplicate test execution detected", out)

        # 7. Missing -v 2 identities when --summary-json is requested -> REJECTED!
        terse_log = "...\n----------------------------------------------------------------------\nRan 3 tests in 0.010s\n\nOK\n"
        rc, out = run_gate(terse_log)
        self.assertEqual(rc, 1, out)
        self.assertIn("missing test execution identities", out)

    def test_scoped_coverage_falls_back_to_full_when_unverifiable_and_supports_small_blog_suite(self) -> None:
        # 1. Real apps.blog in this repo (7 tests) qualifies for SCOPED_FAST with suite-specific coverage (min_tests=0)
        change_blog = [change_policy.Change("M", "apps/blog/views.py", "100644", "100644")]
        blobs = {
            ("base", "apps/blog/views.py"): "def helper(x):\n    return x.strip()\n",
            ("head", "apps/blog/views.py"): "def helper(x):\n    return x.strip().lower()\n",
        }
        res = risk_classifier.classify_changes(
            change_blog,
            read_blob=lambda rev, path: blobs[(rev, path)],
            base_sha="base",
            head_sha="head",
            repo_root=ROOT,
            rev_graph={},
        )
        self.assertEqual(res.profile, "SCOPED_FAST")
        self.assertEqual(res.selected_labels, ("apps.blog",))
        self.assertEqual(res.min_tests, 0)

        # 2. Empty/missing tests in repo_root -> falls back to FULL (never reduces coverage to get green)
        empty_repo = Path(tempfile.mkdtemp(prefix="rastisi-notests-"))
        self.addCleanup(lambda: shutil.rmtree(empty_repo, ignore_errors=True))
        (empty_repo / "apps" / "blog").mkdir(parents=True)
        (empty_repo / "apps" / "blog" / "__init__.py").write_text("", encoding="utf-8")
        (empty_repo / "apps" / "blog" / "views.py").write_text("def helper(x): return x\n", encoding="utf-8")
        res_fallback = risk_classifier.classify_changes(
            change_blog,
            read_blob=lambda rev, path: blobs[(rev, path)],
            base_sha="base",
            head_sha="head",
            repo_root=empty_repo,
            rev_graph={},
        )
        self.assertEqual(res_fallback.profile, "FULL")
        self.assertIn("scoped test coverage could not be reliably established", res_fallback.reason)

    def test_workflow_invariants_redis_parity_no_artifact_promotion_and_trusted_tools(self) -> None:
        self.assertFalse(
            (CI_DIR / "artifact_promotion.py").exists(),
            "artifact_promotion.py must remain deferred and removed until explicitly integrated",
        )
        ci_text = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        workflow = yaml.safe_load(ci_text)
        self.assertNotIn("tests-scoped", workflow["jobs"])
        self.assertIn("RASTISI_TEST_REDIS_URL", workflow["jobs"]["tests-finance-pg"]["env"])
        self.assertIn("trusted-ci-tools", ci_text)
        self.assertIn("--write-manifest", ci_text)
        self.assertIn("--expected-manifest", ci_text)
        self.assertIn("static-core", workflow["jobs"]["tests-tenant"]["needs"])
        self.assertIn("static-core", workflow["jobs"]["tests-postgres"]["needs"])




class FinalTargetedRegressionTests(unittest.TestCase):
    """Regression tests for the 3 final independent-review items before GitHub acceptance."""

    def test_css_allowlist_rejects_deceptive_hiding_and_overlay_patterns(self) -> None:
        base_css = ".product-card { color: #222; padding: 8px; font-size: 14px; }\n"
        # 1. color: transparent; font-size: 0;
        ok1, msg1 = risk_classifier.verify_css_ui_only(
            base_css,
            ".product-card { color: transparent; font-size: 0; }\n",
        )
        self.assertFalse(ok1, msg1)

        # 2. position: absolute; inset: 0; background: white;
        ok2, msg2 = risk_classifier.verify_css_ui_only(
            base_css,
            ".product-card { position: absolute; inset: 0; background: white; }\n",
        )
        self.assertFalse(ok2, msg2)

        # 3. opacity: 0.01;
        ok3, msg3 = risk_classifier.verify_css_ui_only(
            base_css,
            ".product-card { opacity: 0.01; }\n",
        )
        self.assertFalse(ok3, msg3)

        # Additional conservative escalations: negative margin, !important, var()
        for bad_css in (
            ".product-card { margin-left: -9999px; }\n",
            ".product-card { color: #333 !important; }\n",
            ".product-card { color: var(--brand-color); }\n",
        ):
            ok_b, msg_b = risk_classifier.verify_css_ui_only(base_css, bad_css)
            self.assertFalse(ok_b, f"should escalate to FULL: {bad_css!r} ({msg_b})")

        # Even locally valid cosmetic CSS is not proof of rendered visibility.
        ok_safe, msg_safe = risk_classifier.verify_css_ui_only(
            base_css,
            ".product-card { color: #333; padding: 12px; font-size: 15px; border-radius: 6px; }\n",
        )
        self.assertFalse(ok_safe, msg_safe)
        self.assertIn("requires FULL", msg_safe)

    def test_structured_runner_handles_stderr_noise_docstrings_skips_failures_errors_and_parallel(self) -> None:
        import io
        import structured_test_runner

        tmp = Path(tempfile.mkdtemp(prefix="rastisi-struct-runner-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        events_file = tmp / "events.jsonl"

        class SyntheticRunnerCases(unittest.TestCase):
            def test_ordinary_ok(self):
                self.assertEqual(1 + 1, 2)

            def test_with_docstring(self):
                """First docstring line.

                Second docstring line.
                """
                self.assertTrue(True)

            def test_with_stdout_and_stderr_noise(self):
                print("noisy stdout line without newline", end="", flush=True)
                print("noisy stderr log interrupting status", file=sys.stderr, flush=True)
                self.assertTrue(True)

            @unittest.skip("needs PostgreSQL row locks")
            def test_authorized_skip(self):
                pass

            def test_failure(self):
                self.assertEqual(1, 2)

            def test_error(self):
                raise RuntimeError("boom")

        suite = unittest.defaultTestLoader.loadTestsFromTestCase(SyntheticRunnerCases)
        old_env = os.environ.get("RASTISI_TEST_EVENTS_JSONL")
        os.environ["RASTISI_TEST_EVENTS_JSONL"] = str(events_file)
        try:
            stream = io.StringIO()
            runner = structured_test_runner.StructuredTextTestRunner(stream=stream, verbosity=2)
            runner.run(suite)
        finally:
            if old_env is None:
                os.environ.pop("RASTISI_TEST_EVENTS_JSONL", None)
            else:
                os.environ["RASTISI_TEST_EVENTS_JSONL"] = old_env

        parsed = test_gate.parse_structured_events(events_file)
        self.assertEqual(parsed["total_records"], 6)
        self.assertEqual(parsed["duplicate_ids"], [])
        outcomes_by_method = {tid.rsplit(".", 1)[-1]: out for tid, out in parsed["outcomes"].items()}
        self.assertEqual(outcomes_by_method["test_ordinary_ok"], "ok")
        self.assertEqual(outcomes_by_method["test_with_docstring"], "ok")
        self.assertEqual(outcomes_by_method["test_with_stdout_and_stderr_noise"], "ok")
        self.assertEqual(outcomes_by_method["test_authorized_skip"], "skipped")
        self.assertEqual(outcomes_by_method["test_failure"], "fail")
        self.assertEqual(outcomes_by_method["test_error"], "error")
        skip_reasons_by_method = {tid.rsplit(".", 1)[-1]: r for tid, r in parsed["skipped_reasons"].items()}
        self.assertEqual(skip_reasons_by_method["test_authorized_skip"], "needs PostgreSQL row locks")

        # Verify test_gate.py --events-file passes when stderr output has ZERO parseable -v 2 lines (e.g. interrupted by stderr logs)
        tiers_f = tmp / "tiers.json"
        reg_f = tmp / "reg.json"
        exp_f = tmp / "expected.json"
        out_f = tmp / "interrupted_stderr.txt"
        ev_pass_f = tmp / "pass_events.jsonl"
        tiers_f.write_text(json.dumps({"fast": {"database": "sqlite", "labels": ["apps.blog"], "min_tests": 1}}), encoding="utf-8")
        reg_f.write_text(json.dumps({"entries": []}), encoding="utf-8")
        tid = "apps.blog.tests.NoisyTests.test_stderr_interrupted"
        exp_f.write_text(json.dumps([tid]), encoding="utf-8")
        out_f.write_text(
            "test_stderr_interrupted (apps.blog.tests.NoisyTests.test_stderr_interrupted) ... WARNING: stderr noise\n"
            "ok\n----------------------------------------------------------------------\nRan 1 test in 0.010s\n\nOK\n",
            encoding="utf-8",
        )
        ev_pass_f.write_text(json.dumps({"id": tid, "outcome": "ok", "reason": ""}) + "\n", encoding="utf-8")
        proc_ok = subprocess.run(
            [
                sys.executable, str(CI_DIR / "test_gate.py"),
                "--tier", "fast", "--tiers", str(tiers_f), "--registry", str(reg_f),
                "--from-file", str(out_f), "--events-file", str(ev_pass_f),
                "--expected-ids-file", str(exp_f), "--today", "2026-12-16",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(proc_ok.returncode, 0, proc_ok.stdout + proc_ok.stderr)
        self.assertIn("gate passed", proc_ok.stdout)

        # Missing identity in structured events -> REJECTED
        ev_miss_f = tmp / "miss_events.jsonl"
        ev_miss_f.write_text("", encoding="utf-8")
        proc_miss = subprocess.run(
            [
                sys.executable, str(CI_DIR / "test_gate.py"),
                "--tier", "fast", "--tiers", str(tiers_f), "--registry", str(reg_f),
                "--from-file", str(out_f), "--events-file", str(ev_miss_f),
                "--expected-ids-file", str(exp_f), "--today", "2026-12-16",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(proc_miss.returncode, 1)
        self.assertIn("missing test execution identities", proc_miss.stdout)

        # Duplicate identity in structured events -> REJECTED
        ev_dup_f = tmp / "dup_events.jsonl"
        ev_dup_f.write_text(
            json.dumps({"id": tid, "outcome": "ok", "reason": ""}) + "\n"
            + json.dumps({"id": tid, "outcome": "ok", "reason": ""}) + "\n",
            encoding="utf-8",
        )
        out_f.write_text("Ran 2 tests in 0.010s\n\nOK\n", encoding="utf-8")
        proc_dup = subprocess.run(
            [
                sys.executable, str(CI_DIR / "test_gate.py"),
                "--tier", "fast", "--tiers", str(tiers_f), "--registry", str(reg_f),
                "--from-file", str(out_f), "--events-file", str(ev_dup_f),
                "--expected-ids-file", str(exp_f), "--today", "2026-12-16",
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(proc_dup.returncode, 1)
        self.assertIn("duplicate test execution detected", proc_dup.stdout)

    def test_verify_shard_receipts_rejects_foreign_and_duplicate_skipped_ids(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-skip-rec-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        sha = "e49def72c71129da5eff5c78876c5f3a3186d8f9"
        ids = [f"apps.content.tests.ContentTests.test_{i}" for i in range(1083)]
        labels_sha = test_gate.sha256_lines(["apps.content"])
        expected_shards = {
            "tenant_content": {
                "database": "sqlite",
                "labels": ["apps.content"],
                "labels_count": 1,
                "discovered_labels_sha256": labels_sha,
                "expected_count": len(ids),
                "expected_tests_sha256": test_gate.sha256_lines(sorted(ids)),
                "expected_test_ids": sorted(ids),
            }
        }

        def write_content_receipt(skipped_tests: list[dict], skipped_count: int) -> None:
            sorted_ids = sorted(ids)
            (tmp / "tenant_content.json").write_text(
                json.dumps(
                    {
                        "tier": "tenant_content",
                        "database": "sqlite",
                        "ran": len(ids),
                        "executed": len(ids) - skipped_count,
                        "skipped": skipped_count,
                        "unauthorized_skipped": 0,
                        "skipped_tests": skipped_tests,
                        "min_tests": 1020,
                        "labels_count": 1,
                        "discovered_labels_sha256": labels_sha,
                        "expected_count": len(sorted_ids),
                        "expected_tests_sha256": test_gate.sha256_lines(sorted_ids),
                        "executed_ids_count": len(sorted_ids),
                        "executed_tests_sha256": test_gate.sha256_lines(sorted_ids),
                        "executed_test_ids": sorted_ids,
                        "missing_test_ids": [],
                        "unexpected_test_ids": [],
                        "duplicate_test_ids": [],
                        "target_sha": sha,
                        "run_id": "200",
                        "run_attempt": "1",
                        "passed": True,
                        "problems": [],
                    }
                ),
                encoding="utf-8",
            )

        # Valid authorized SQLite skip inside expected set -> ACCEPTED
        write_content_receipt(
            [{"id": ids[0], "reason": "needs PostgreSQL row locks", "category": "postgresql_required", "authorized": True}],
            skipped_count=1,
        )
        ok_valid, errs_valid, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["tenant_content"],
            aggregate_min_tests=1020,
            trusted_per_shard_min={"tenant_content": 1020},
            trusted_per_shard_db={"tenant_content": "sqlite"},
            expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="200", expected_run_attempt="1",
        )
        self.assertTrue(ok_valid, errs_valid)

        # Case A: Foreign skipped test ID absent from expected & executed sets -> REJECTED
        write_content_receipt(
            [{"id": "apps.other.tests.FakeTests.test_foreign", "reason": "needs PostgreSQL row locks"}],
            skipped_count=1,
        )
        ok_foreign, errs_foreign, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["tenant_content"],
            aggregate_min_tests=1020,
            trusted_per_shard_min={"tenant_content": 1020},
            trusted_per_shard_db={"tenant_content": "sqlite"},
            expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="200", expected_run_attempt="1",
        )
        self.assertFalse(ok_foreign)
        self.assertTrue(any("absent from independently discovered expected_test_ids" in e for e in errs_foreign), errs_foreign)

        # Case B: Duplicate skipped test IDs -> REJECTED
        write_content_receipt(
            [
                {"id": ids[0], "reason": "needs PostgreSQL row locks"},
                {"id": ids[0], "reason": "needs PostgreSQL row locks"},
            ],
            skipped_count=2,
        )
        ok_dup, errs_dup, _ = verify_aggregate.verify_shard_receipts(
            tmp, ["tenant_content"],
            aggregate_min_tests=1020,
            trusted_per_shard_min={"tenant_content": 1020},
            trusted_per_shard_db={"tenant_content": "sqlite"},
            expected_shards=expected_shards,
            expected_sha=sha, expected_run_id="200", expected_run_attempt="1",
        )
        self.assertFalse(ok_dup)
        self.assertTrue(any("duplicate skipped_tests ID" in e for e in errs_dup), errs_dup)

    def test_real_release_history_template_heading_change_qualifies_as_text_only(self) -> None:
        rel_path = "apps/ops_center/templates/ops_center/release_history.html"
        old_html = (ROOT / rel_path).read_text(encoding="utf-8")
        # Change only the reviewed <h1> heading text inside pa-pagehead
        new_html = old_html.replace("<h1>", "<h1>به‌روزرسانی: ", 1)
        self.assertNotEqual(old_html, new_html)
        res = risk_classifier.classify_changes(
            [change_policy.Change("M", rel_path, "100644", "100644")],
            read_blob=lambda rev, path: old_html if rev == "base" else new_html,
            base_sha="base",
            head_sha="head",
            repo_root=ROOT,
        )
        self.assertEqual(res.profile, "TEXT_ONLY", res.reason)
        self.assertEqual(res.route, "text_only")
        self.assertEqual(res.min_tests, 0)



class FinalAcceptanceClosureRegressionTests(unittest.TestCase):
    """Regression tests for Final CI/CD Safe Acceleration acceptance fixes (Corrections A, C, D)."""

    def test_legacy_empty_module_policy_distinguishes_verified_legacy_from_missing_scoped_or_stale(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-legacy-empty-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        pkg = tmp / "apps" / "demo" / "tests"
        pkg.mkdir(parents=True)
        (tmp / "apps" / "__init__.py").write_text("", encoding="utf-8")
        (tmp / "apps" / "demo" / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "__init__.py").write_text("", encoding="utf-8")

        # 1. Genuine empty legacy module (docstring only, zero test methods/classes)
        (pkg / "test_legacy_doc_only.py").write_text('"""Historical note only."""\n', encoding="utf-8")
        # 2. Module that now has a real test method (stale allowlist entry)
        (pkg / "test_now_has_real_test.py").write_text(
            "import unittest\nclass RealTests(unittest.TestCase):\n    def test_real(self): pass\n",
            encoding="utf-8",
        )
        # 3. Unlisted empty module (accidentally emptied real test file)
        (pkg / "test_accidentally_emptied.py").write_text("\n", encoding="utf-8")
        # 4. Syntax-broken module
        (pkg / "test_broken_syntax.py").write_text("def broken(:\n", encoding="utf-8")

        tiers_cfg = {
            "_verified_empty_legacy_modules": [
                "apps.demo.tests.test_legacy_doc_only",
            ]
        }

        # Valid full-suite legacy empty module is allowed
        allowed, errs = test_gate.resolve_verified_empty_legacy_labels(
            tiers_cfg,
            ["apps.demo.tests.test_legacy_doc_only", "apps.demo.tests.test_real"],
            {"apps.demo.tests.test_legacy_doc_only": 0, "apps.demo.tests.test_real": 5},
            repo_root=str(tmp),
            is_scoped=False,
        )
        self.assertEqual(errs, [])
        self.assertEqual(allowed, frozenset({"apps.demo.tests.test_legacy_doc_only"}))

        # Scoped suite NEVER allows zero-test labels even if listed in _verified_empty_legacy_modules
        sc_allowed, sc_errs = test_gate.resolve_verified_empty_legacy_labels(
            tiers_cfg,
            ["apps.demo.tests.test_legacy_doc_only"],
            {"apps.demo.tests.test_legacy_doc_only": 0},
            repo_root=str(tmp),
            is_scoped=True,
        )
        self.assertEqual(sc_allowed, frozenset())
        self.assertEqual(sc_errs, [])

        # verify_execution_integrity allows verified legacy empty module in full suite,
        # but rejects unlisted empty module and rejects scoped empty module
        identities = {
            "executed_ids": ["apps.demo.tests.test_real.RealTests.test_one"],
            "duplicate_ids": [],
            "outcomes": {"apps.demo.tests.test_real.RealTests.test_one": "ok"},
            "skipped_reasons": {},
            "total_records": 1,
        }
        probs_ok, *_ = test_gate.verify_execution_integrity(
            ran=1,
            skipped=0,
            min_tests=1,
            database="sqlite",
            identities=identities,
            expected_ids=["apps.demo.tests.test_real.RealTests.test_one"],
            per_label_counts={"apps.demo.tests.test_legacy_doc_only": 0, "apps.demo.tests.test_real": 1},
            allowed_empty_labels=allowed,
        )
        self.assertEqual(probs_ok, [])

        probs_unlisted, *_ = test_gate.verify_execution_integrity(
            ran=1,
            skipped=0,
            min_tests=1,
            database="sqlite",
            identities=identities,
            expected_ids=["apps.demo.tests.test_real.RealTests.test_one"],
            per_label_counts={"apps.demo.tests.test_accidentally_emptied": 0, "apps.demo.tests.test_real": 1},
            allowed_empty_labels=allowed,
        )
        self.assertTrue(any("discovered zero tests" in p for p in probs_unlisted), probs_unlisted)

        # Missing file in _verified_empty_legacy_modules fails closed
        missing_cfg = {"_verified_empty_legacy_modules": ["apps.demo.tests.test_does_not_exist"]}
        _, miss_errs = test_gate.resolve_verified_empty_legacy_labels(
            missing_cfg,
            ["apps.demo.tests.test_does_not_exist"],
            {"apps.demo.tests.test_does_not_exist": 0},
            repo_root=str(tmp),
            is_scoped=False,
        )
        self.assertTrue(any("does not exist" in e for e in miss_errs), miss_errs)

        # Stale entry (module now has real tests) fails closed (both via discovered count > 0 and AST)
        stale_cfg = {"_verified_empty_legacy_modules": ["apps.demo.tests.test_now_has_real_test"]}
        _, stale_errs_count = test_gate.resolve_verified_empty_legacy_labels(
            stale_cfg,
            ["apps.demo.tests.test_now_has_real_test"],
            {"apps.demo.tests.test_now_has_real_test": 1},
            repo_root=str(tmp),
            is_scoped=False,
        )
        self.assertTrue(any("stale" in e for e in stale_errs_count), stale_errs_count)
        _, stale_errs_ast = test_gate.resolve_verified_empty_legacy_labels(
            stale_cfg,
            ["apps.demo.tests.test_now_has_real_test"],
            {"apps.demo.tests.test_now_has_real_test": 0},
            repo_root=str(tmp),
            is_scoped=False,
        )
        self.assertTrue(any("stale" in e for e in stale_errs_ast), stale_errs_ast)

        # Syntax-broken module fails closed
        broken_cfg = {"_verified_empty_legacy_modules": ["apps.demo.tests.test_broken_syntax"]}
        _, broken_errs = test_gate.resolve_verified_empty_legacy_labels(
            broken_cfg,
            ["apps.demo.tests.test_broken_syntax"],
            {"apps.demo.tests.test_broken_syntax": 0},
            repo_root=str(tmp),
            is_scoped=False,
        )
        self.assertTrue(any("could not be parsed" in e for e in broken_errs), broken_errs)

    def test_css_classifier_rejects_same_color_extreme_margins_overlay_and_broad_selectors(self) -> None:
        base_css = ".product-card { color: #222; padding: 8px; font-size: 14px; }\n"
        deceptive_cases = [
            # Identical / near-identical foreground & background colors
            ".product-card { color: #ffffff; background-color: #ffffff; }\n",
            ".product-card { color: white; background: #fff; }\n",
            ".product-card { color: rgb(255, 255, 255); background-color: #fefefe; }\n",
            ".product-card { color: #222222; background-color: #292929; }\n",
            # Unpaired light foreground or unpaired background (unprovable inherited contrast)
            ".product-card { color: #ffffff; }\n",
            ".product-card { color: #eeeeee; }\n",
            ".product-card { background-color: #222222; }\n",
            # Split across two rulesets to evade single-block contrast check
            ".product-card { color: #fff; }\n.product-card { background-color: #fff; }\n",
            # Extreme positive margins / padding / letter-spacing / viewport displacement
            ".product-card { margin-left: 9999px; }\n",
            ".product-card { margin-top: 500px; }\n",
            ".product-card { margin-left: 100vw; }\n",
            ".product-card { padding-left: 500px; }\n",
            ".product-card { letter-spacing: 200px; }\n",
            # Overlay via huge border or box-shadow spread or giant font-size
            ".product-card { border: 9999px solid #ffffff; }\n",
            ".product-card { box-shadow: 0 0 0 9999px #ffffff; }\n",
            ".product-card { font-size: 500px; }\n",
            # Broad or interactive element selectors
            "button { color: #222; padding: 8px; }\n",
            "* { padding: 4px; }\n",
            "form { margin: 8px; }\n",
        ]
        for bad_css in deceptive_cases:
            ok, msg = risk_classifier.verify_css_ui_only(base_css, bad_css)
            self.assertFalse(ok, f"deceptive CSS must escalate to FULL: {bad_css!r} (got ok: {msg})")

        # Bounded, high-contrast rules still require FULL.
        safe_css = (
            ".product-card { color: #111111; background-color: #f8f9fa; "
            "padding: 12px; margin-bottom: 16px; border: 1px solid #cccccc; "
            "border-radius: 6px; font-size: 15px; }\n"
        )
        ok_safe, msg_safe = risk_classifier.verify_css_ui_only(base_css, safe_css)
        self.assertFalse(ok_safe, msg_safe)
        self.assertIn("requires FULL", msg_safe)

    def test_verify_aggregate_rejects_mismatched_attempt_and_unauthorized_empty_legacy_labels(self) -> None:
        tmp = Path(tempfile.mkdtemp(prefix="rastisi-agg-retry-"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        receipts_dir = tmp / "receipts"
        receipts_dir.mkdir()

        tids = ["apps.storefront_builder.tests.test_a.T.test_1"]
        labels = [
            "apps.storefront_builder.tests.test_a",
            "apps.storefront_builder.tests.test_r32_browser_fix",
        ]
        receipt = {
            "tier": "tenant_storefront_3",
            "database": "sqlite",
            "passed": True,
            "ran": 1,
            "executed": 1,
            "skipped": 0,
            "min_tests": 1,
            "labels_count": len(labels),
            "discovered_labels_sha256": test_gate.sha256_lines(labels),
            "verified_empty_legacy_labels": ["apps.storefront_builder.tests.test_r32_browser_fix"],
            "executed_test_ids": tids,
            "executed_tests_sha256": test_gate.sha256_lines(tids),
            "expected_tests_sha256": test_gate.sha256_lines(tids),
            "skipped_tests": [],
            "target_sha": "a" * 40,
            "run_id": "999",
            "run_attempt": "1",
        }
        (receipts_dir / "tenant_storefront_3.json").write_text(json.dumps(receipt), encoding="utf-8")

        expected_shards = {
            "tenant_storefront_3": {
                "labels_count": len(labels),
                "discovered_labels_sha256": test_gate.sha256_lines(labels),
                "verified_empty_legacy_labels": ["apps.storefront_builder.tests.test_r32_browser_fix"],
                "expected_test_ids": tids,
                "expected_tests_sha256": test_gate.sha256_lines(tids),
            }
        }

        # Exact match passes
        ok, errs, _ = verify_aggregate.verify_shard_receipts(
            receipts_dir,
            ["tenant_storefront_3"],
            aggregate_min_tests=1,
            trusted_per_shard_min={"tenant_storefront_3": 1},
            trusted_per_shard_db={"tenant_storefront_3": "sqlite"},
            trusted_empty_legacy_modules={"apps.storefront_builder.tests.test_r32_browser_fix"},
            expected_shards=expected_shards,
            expected_sha="a" * 40,
            expected_run_id="999",
            expected_run_attempt="1",
        )
        self.assertTrue(ok, errs)

        # Mixed run_attempt (e.g. attempt 1 receipt consumed by attempt 2 partial retry) fails closed
        ok_retry, errs_retry, _ = verify_aggregate.verify_shard_receipts(
            receipts_dir,
            ["tenant_storefront_3"],
            aggregate_min_tests=1,
            trusted_per_shard_min={"tenant_storefront_3": 1},
            trusted_per_shard_db={"tenant_storefront_3": "sqlite"},
            trusted_empty_legacy_modules={"apps.storefront_builder.tests.test_r32_browser_fix"},
            expected_shards=expected_shards,
            expected_sha="a" * 40,
            expected_run_id="999",
            expected_run_attempt="2",
        )
        self.assertFalse(ok_retry)
        self.assertTrue(any("run_attempt" in e for e in errs_retry), errs_retry)

        # Unauthorized empty legacy label fails closed
        ok_unauth, errs_unauth, _ = verify_aggregate.verify_shard_receipts(
            receipts_dir,
            ["tenant_storefront_3"],
            aggregate_min_tests=1,
            trusted_per_shard_min={"tenant_storefront_3": 1},
            trusted_per_shard_db={"tenant_storefront_3": "sqlite"},
            trusted_empty_legacy_modules=set(),
            expected_shards=expected_shards,
            expected_sha="a" * 40,
            expected_run_id="999",
            expected_run_attempt="1",
        )
        self.assertFalse(ok_unauth)
        self.assertTrue(any("unauthorized verified_empty_legacy_labels" in e for e in errs_unauth), errs_unauth)

if __name__ == "__main__":
    unittest.main(verbosity=2)


class OpsCenterBrowserAndPostgresCIIntegrationTests(unittest.TestCase):
    """Verify Corrections 2 & 3: isolated fast-tier discovery, dedicated ops_browser tier, and security_pg concurrency."""

    def test_tiers_and_ci_workflow_enforce_ops_browser_and_security_pg_concurrency(self) -> None:
        tiers = json.loads((CI_DIR / "tiers.json").read_text(encoding="utf-8"))
        self.assertIn("ops_browser", tiers)
        self.assertIn("apps.ops_center.tests_browser", tiers["ops_browser"]["labels"])
        self.assertGreaterEqual(int(tiers["ops_browser"]["min_tests"]), 4)

        sec_labels = tiers["security_pg"]["labels"]
        self.assertIn("apps.ops_center.tests.V2TransactionalConcurrencyTests", sec_labels)
        self.assertIn("apps.ops_center.tests.V3BlockingCorrectionsRegressionTests", sec_labels)

        ci_yml = (CI_DIR.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("--tier ops_browser", ci_yml)
        self.assertIn('RASTISI_REQUIRE_PLAYWRIGHT: "1"', ci_yml)
        self.assertIn('RASTISI_RUN_BROWSER_TESTS: "1"', ci_yml)
        self.assertIn('--require-shards "ops_browser"', ci_yml)

    def test_verify_aggregate_accepts_valid_ops_browser_receipt_and_rejects_skipped(self) -> None:
        from verify_aggregate import load_trusted_thresholds, verify_shard_receipts

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            sha = "a" * 40
            ids = [
                "apps.ops_center.tests_browser.OpsCenterPlaywrightRegressionTests.test_a",
                "apps.ops_center.tests_browser.OpsCenterPlaywrightRegressionTests.test_b",
                "apps.ops_center.tests_browser.OpsCenterPlaywrightRegressionTests.test_c",
                "apps.ops_center.tests_browser.OpsCenterPlaywrightRegressionTests.test_d",
            ]
            labels = ["apps.ops_center.tests_browser"]
            labels_sha = hashlib.sha256("\n".join(labels).encode("utf-8")).hexdigest()
            ids_sha = hashlib.sha256("\n".join(sorted(ids)).encode("utf-8")).hexdigest()

            expected_shards = {
                "ops_browser": {
                    "database": "sqlite",
                    "labels": labels,
                    "labels_count": 1,
                    "verified_empty_legacy_labels": [],
                    "discovered_labels_sha256": labels_sha,
                    "expected_count": 4,
                    "expected_tests_sha256": ids_sha,
                    "expected_test_ids": sorted(ids),
                }
            }
            per_min, per_db, agg_min, thr_errs = load_trusted_thresholds(
                CI_DIR / "tiers.json", ["ops_browser"]
            )
            self.assertEqual(thr_errs, [])

            good_receipt = {
                "tier": "ops_browser",
                "database": "sqlite",
                "passed": True,
                "status": "passed",
                "executed_test_ids": sorted(ids),
                "exit_code": 0,
                "ran": 4,
                "executed": 4,
                "skipped_count": 0,
                "skipped_tests": [],
                "min_tests": 4,
                "labels": labels,
                "labels_count": 1,
                "verified_empty_legacy_labels": [],
                "discovered_labels_sha256": labels_sha,
                "discovered_expected_count": 4,
                "expected_tests_sha256": ids_sha,
                "executed_tests_sha256": ids_sha,
                "target_sha": sha,
                "run_id": "555",
                "run_attempt": "1",
            }
            (tmp / "ops_browser.json").write_text(json.dumps(good_receipt), encoding="utf-8")
            ok, errs, _ = verify_shard_receipts(
                tmp,
                ["ops_browser"],
                aggregate_min_tests=agg_min,
                trusted_per_shard_min=per_min,
                trusted_per_shard_db=per_db,
                expected_shards=expected_shards,
                expected_sha=sha,
                expected_run_id="555",
                expected_run_attempt="1",
            )
            self.assertTrue(ok, errs)

            # Silent skip in ops_browser MUST be rejected
            bad_receipt = dict(good_receipt)
            bad_receipt["executed"] = 3
            bad_receipt["skipped_count"] = 1
            bad_receipt["skipped_tests"] = [{"id": ids[0], "reason": "Playwright not installed"}]
            (tmp / "ops_browser.json").write_text(json.dumps(bad_receipt), encoding="utf-8")
            ok_bad, errs_bad, _ = verify_shard_receipts(
                tmp,
                ["ops_browser"],
                aggregate_min_tests=agg_min,
                trusted_per_shard_min=per_min,
                trusted_per_shard_db=per_db,
                expected_shards=expected_shards,
                expected_sha=sha,
                expected_run_id="555",
                expected_run_attempt="1",
            )
            self.assertFalse(ok_bad)
            self.assertTrue(errs_bad)
