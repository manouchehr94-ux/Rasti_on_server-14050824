"""Explicit Windows-only acceptance gate; never silently skip."""
import os
import shutil
import subprocess
import sys
import unittest


class NativePowerShellTests(unittest.TestCase):
    def test_native_powershell_51_preserves_quoted_multiline_python(self):
        self.assertEqual(os.name, "nt", "Native Windows required")
        self.assertTrue(shutil.which("powershell.exe"), "Windows PowerShell missing")
        ps = """$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { exit 2 }
$PreflightPy = @'
import os
expected_db = os.environ["RASTISI_QA_DB_PATH"]
assert expected_db == "sentinel"
print("WINDOWS_MULTIPROC_LOCK_PASS")
'@
$LockOut = $PreflightPy | & $env:QA_TEST_PYTHON -
if ($LASTEXITCODE -ne 0 -or ($LockOut -notcontains "WINDOWS_MULTIPROC_LOCK_PASS")) { exit 1 }
"""
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
            env={**os.environ, "QA_TEST_PYTHON": sys.executable, "RASTISI_QA_DB_PATH": "sentinel"},
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
