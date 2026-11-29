"""Measure the proposed CSS-only checks without changing the full CI verdict."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic

from change_policy import DOCUMENTARY_CHANGES, git, pr_diff

CSS = "apps/dashboard/static/css/merchant_product_list.css"
FIXTURE = "apps.dashboard.tests.test_product_list_browser.ProductListBrowserTests"
PRODUCT_TESTS = (
    "apps.dashboard.tests.test_catalog_store_isolation.DashboardCatalogTwoStoreIsolationTests",
    "apps.dashboard.tests.test_product_variant_views",
)
CALIBRATION_FILES = {
    ".github/workflows/ci.yml",
    "tools/ci/ui_shadow.py",
    "tools/ci/test_ui_shadow.py",
    "apps/dashboard/tests/test_product_list_browser.py",
}


def classify(data, tested):
    """Return a report-only route for an exact, verified main-targeted PR."""
    try:
        pr = data["pull_request"]
        if pr["base"]["ref"] != "main" or git("rev-parse", "HEAD").decode().strip() != tested:
            return "full", "base branch or tested checkout differs"
        effective, intent = pr_diff(pr["base"]["sha"], pr["head"]["sha"], tested)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        return "full", "PR Git provenance could not be verified"

    if not effective or set(effective) != set(intent):
        return "full", "empty or differing integrated and intent diffs"
    if any((c.status, c.old_mode, c.new_mode) not in DOCUMENTARY_CHANGES for c in effective):
        return "full", "unsupported path mode or Git operation"

    if len(effective) == 1 and effective[0].path == CSS and effective[0].status == "M":
        # Conservative on escaped CSS and all URL-bearing syntax, including
        # data URIs, custom imports, and relative files. CSS is case-insensitive.
        blob = git("show", f"{tested}:{CSS}").decode("utf-8")
        if re.search(r"\\|@import|\b(?:url|image(?:-set)?|src)\s*\(", blob, re.I):
            return "full", "CSS contains a resource reference or escape"
        return "ui", "only the allowlisted merchant product-list CSS was edited"

    paths = {c.path for c in effective}
    if {"tools/ci/ui_shadow.py", ".github/workflows/ci.yml"} <= paths <= CALIBRATION_FILES:
        return "calibration", "verify the observer and a synthetic layout failure"
    return "full", "diff is outside the UI shadow allowlist"


def run_checks(evidence, name, labels, *, minimum=1, broken=False):
    env = {**os.environ, "RASTISI_PRODUCT_LIST_BROWSER": "1"}
    env.pop("RASTISI_UI_SHADOW_BREAK", None)
    if broken:
        env["RASTISI_UI_SHADOW_BREAK"] = "1"
    started = monotonic()
    try:
        result = subprocess.run(
            [sys.executable, "manage.py", "test", *labels, "--parallel", "1", "--noinput"],
            env=env, capture_output=True, text=True, timeout=240,
        )
    except subprocess.TimeoutExpired:
        (evidence / f"{name}.log").write_text("Targeted command exceeded 240 seconds.\n", encoding="utf-8")
        return {"scenario": name, "seconds": round(monotonic() - started, 2),
                "tests": 0, "passed": False, "reason": "timeout"}
    elapsed = round(monotonic() - started, 2)
    log = result.stdout + "\n" + result.stderr
    (evidence / f"{name}.log").write_text(log, encoding="utf-8")
    match = re.search(r"^Ran (\d+) tests? in ", log, re.M)
    count = int(match[1]) if match else 0
    ran = count >= minimum and "skipped=" not in log
    if broken:
        failure = re.search(r"^FAILED \(failures=(\d+)\)$", log, re.M)
        passed = bool(result.returncode == 1 and ran and failure and
                      log.count("AssertionError: False is not true : UI_SHADOW_LAYOUT_REGRESSION") == int(failure[1]))
    else:
        passed = result.returncode == 0 and ran
    return {"scenario": name, "seconds": elapsed, "tests": count, "passed": passed}


def main():
    started = monotonic()
    try:
        data = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        route, reason = classify(data, os.environ["TEST_REF"])
    except (OSError, ValueError, subprocess.SubprocessError):
        route, reason = "full", "could not read or decode the verified diff"
    reported = f"UI shadow: {route} — {reason}. Full CI remains enabled.\n"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(reported + "\n")
    print(reported, end="")
    if route == "full":
        return 0

    evidence = Path(os.environ["RUNNER_TEMP"]) / "ui-shadow"
    evidence.mkdir(exist_ok=True)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("evidence=true\n")
    results = [run_checks(evidence, "browser-baseline", (FIXTURE,)),
               run_checks(evidence, "product-and-tenant", PRODUCT_TESTS, minimum=10)]
    if route == "calibration" and results[0]["passed"]:
        results.append(run_checks(evidence, "injected-overflow", (FIXTURE,), broken=True))
    report = {"route": route, "reason": reason, "results": results,
              "total_seconds": round(monotonic() - started, 2)}
    (evidence / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write("\n```json\n" + json.dumps(report, indent=2) + "\n```\n")
    print(json.dumps(report))
    return 0 if all(result["passed"] for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
