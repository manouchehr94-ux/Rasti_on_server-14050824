"""Static guarantees about the Windows preview launcher.

PowerShell is not available where this repository is tested, so the launcher has never been executed or parsed here (the documentation says so).
What CAN be checked on any machine, and is checked here, are the properties the owner relies on and that a careless edit could break: no
non-ASCII byte (Windows PowerShell 5.1 reads a BOM-less UTF-8 file as ANSI, and a curly quote then ends a string), nothing deleted except the
preview's own database file and this process's environment variables, the owner's working tree used for reading a Python environment only, no
browser or Playwright installation, the isolated SQLite path, a scrubbed environment, and a server started with ``--noreload`` behind the
SQLite-and-DEBUG-only guard. This is a text check, not a substitute for running the script on Windows.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
QA = ROOT / "tools" / "domain_qa"
START = (QA / "Start-DomainPreview.ps1").read_text(encoding="utf-8")
FAKE = (QA / "Set-FakeInternet.ps1").read_text(encoding="utf-8")
SERVER = (QA / "fake_infra_server.py").read_text(encoding="utf-8")


def code_only(text: str) -> str:
    text = re.sub(r"<#.*?#>", "", text, flags=re.S)
    return "\n".join(line for line in text.splitlines() if not line.strip().startswith("#"))


class LauncherStaticTests(unittest.TestCase):
    def test_only_ascii_and_lf_line_endings(self):
        for name, text in (("Start-DomainPreview.ps1", START), ("Set-FakeInternet.ps1", FAKE)):
            with self.subTest(name):
                self.assertEqual([c for c in text if ord(c) > 127], [], "a non-ASCII character can break Windows PowerShell 5.1")
                self.assertNotIn("\r", text, ".gitattributes pins *.ps1 to LF")

    def test_nothing_is_deleted_except_environment_variables_and_the_preview_database(self):
        for line in code_only(START).splitlines():
            if "Remove-Item" in line:
                self.assertTrue('"Env:"' in line or "$dbPath" in line, f"unexpected deletion: {line.strip()}")
        for forbidden in ("Remove-Item -Recurse", "rmdir", "rd /s", "del /"):
            self.assertNotIn(forbidden, code_only(START))
        self.assertIn("if ($Reset -and (Test-Path -LiteralPath $dbPath))", START, "-Reset deletes only the preview database")

    def test_the_owners_working_tree_is_only_ever_read_for_a_python_environment(self):
        lines = [line for line in code_only(START).splitlines() if "$ExistingRepo" in line]
        for line in lines:
            self.assertNotRegex(line, r"\bgit\b", line)
            self.assertNotRegex(line, r"Set-Location|Remove-Item|Copy-Item|Move-Item|Set-Content|New-Item", line)
        self.assertIn(r'Join-Path $ExistingRepo ".venv\Scripts\python.exe"', START)
        self.assertIn("must be different, separate folders", START, "the preview folder may not contain or lie inside the owner's tree")
        # every git command works inside the preview's own clone
        for line in code_only(START).splitlines():
            if '"git"' in line and "Invoke-Native" in line:
                self.assertTrue("$srcDir" in line, f"a git command outside the preview clone: {line.strip()}")

    def test_no_browser_or_playwright_is_installed(self):
        executable = code_only(START + "\n" + FAKE).lower()
        for word in ("playwright", "chromium", "npm ", "npx ", "winget", "choco", "msiexec", "install-module"):
            self.assertNotIn(word, executable)
        self.assertIn("pip", executable)           # the only installer: pip, and only inside the launcher's own virtual environment
        self.assertEqual(len(re.findall(r'"-m", "pip", "install"', executable)), 2)
        self.assertIn('$venv = join-path $previewroot "venv"', executable)

    def test_the_environment_is_isolated_and_the_database_is_one_explicit_sqlite_file(self):
        self.assertIn("RASTISI_|DJANGO_|DATABASE_|PAYMENT_", START, "inherited settings are scrubbed from this process")
        self.assertIn('$env:RASTISI_SQLITE_PATH = $dbPath', START)
        self.assertIn('$env:DJANGO_DEBUG = "True"', START)
        self.assertIn('$env:RASTISI_DEFAULT_PLAN_CODE = "none"', START)
        self.assertIn('$env:RASTISI_DEV_OTP_CODE = "123456"', START, "the fixed code exists only with DEBUG and the console SMS backend")
        scrub = START.index("$inherited")
        setting = START.index("$env:RASTISI_SQLITE_PATH")
        self.assertLess(scrub, setting, "scrub first, then set the preview's own values")
        self.assertNotIn("DATABASE_URL =", code_only(START))

    def test_the_simulated_dns_mode_is_explicit_and_every_scenario_can_be_chosen(self):
        self.assertIn('$env:RASTISI_DNS_VERIFICATION_MODE = "simulated"', START)
        self.assertLess(START.index("$inherited"), START.index('$env:RASTISI_DNS_VERIFICATION_MODE'), "an inherited value is scrubbed first")
        for action in ("txt-missing", "txt-on", "txt-wrong", "txt-pending", "txt-unavailable", "routing-on", "tls-on", "all-on", "reset"):
            self.assertIn(f'"{action}"', FAKE)
        for scenario in ("missing", "correct", "wrong", "pending", "unavailable"):
            self.assertIn(f'"set", "txt", "{scenario}"', FAKE)
        self.assertNotIn("RASTISI_DNS_VERIFICATION_MODE", FAKE, "the helper only changes the scenario, never the mode")

    def test_fixtures_are_prepared_by_the_command_and_nothing_edits_the_database_by_hand(self):
        executable = code_only(START)
        self.assertIn('"prepare_domain_preview"', executable)
        self.assertIsNone(re.search(r"\bsqlite3(\.exe)?\s", executable), "the database file is only named, never opened with a client")
        for word in ("INSERT ", "UPDATE ", "DELETE FROM", "shell -c", "dbshell"):
            self.assertNotIn(word, executable, word)

    def test_the_server_is_the_guarded_noreload_development_server(self):
        self.assertIn(r'tools\domain_qa\fake_infra_server.py") runserver', START)
        self.assertIn('"--noreload"', SERVER)
        self.assertIn("refusing to start: this QA tool only runs with DEBUG on, a SQLite database and the simulated DNS mode", SERVER, "the tool refuses any other situation")
        self.assertIn("127.0.0.1:$Port", START, "bound to the loopback interface only")

    def test_the_failure_paths_stop_with_a_message_and_do_not_continue(self):
        self.assertIn('$ErrorActionPreference = "Stop"', START)
        for needle in ("git clone failed", "Could not check out", "pip install failed", "migrate failed", "prepare_domain_preview failed", "is already in use"):
            self.assertIn(needle, START)
        self.assertIn("The new environment is not usable", START)

    def test_the_fake_internet_helper_changes_only_a_state_file_through_the_preview_python(self):
        executable = code_only(FAKE)
        for word in ("Invoke-WebRequest", "Invoke-RestMethod", "Remove-Item", "Set-Content", "git "):
            self.assertNotIn(word, executable)
        self.assertIn("fake_infra_server.py", FAKE)

    def test_fake_infra_state_is_isolated_per_preview_root(self):
        self.assertIn('$env:RASTISI_FAKE_INFRA_STATE = $statePath', START)
        self.assertIn('fake-infra-state-path.txt', START)
        self.assertIn('fake-infra-state-path.txt', FAKE)
        self.assertIn('$env:RASTISI_FAKE_INFRA_STATE', FAKE)
        self.assertIn('-PreviewRoot `"$PreviewRoot`"', START)

    def test_resolved_django_settings_are_verified_before_migrating(self):
        self.assertIn('Resolved Django settings check failed', START)
        self.assertLess(
            START.index('Resolved Django settings check failed'),
            START.index('"migrate", "--noinput"'),
            "settings assertion must run before migrate",
        )

    def test_settings_check_has_no_backslash_escaped_double_quotes(self):
        lines = [line for line in START.splitlines() if line.startswith("$settingsCheck = ")]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("$settingsCheck = '") and lines[0].endswith("'"))
        self.assertNotIn("\\", lines[0], "no backslash escapes inside PowerShell $settingsCheck literal")

    def test_fake_internet_controller_fails_closed_without_valid_state_marker(self):
        self.assertIn("Missing isolated Fake DNS state marker", FAKE)
        self.assertIn("Refusing to fall back to global TEMP state", FAKE)
        self.assertIn("must reside inside PreviewRoot", FAKE)
