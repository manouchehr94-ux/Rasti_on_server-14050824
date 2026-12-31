"""Owner QA regression: Windows PowerShell 5.1 must not pass Python source as -c."""
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "owner_qa_unified_integration.ps1"


class OwnerQaWindowsPreflightTransportTests(unittest.TestCase):
    def test_preflight_source_is_ascii_and_valid_python_sent_through_stdin(self):
        text = SCRIPT.read_text(encoding="utf-8-sig")
        source = text.split("$PreflightPy = @'\n", 1)[1].split("\n'@", 1)[0]
        source.encode("ascii")  # PS 5.1 default native pipeline encoding is ASCII.
        compile(source, "owner_qa_preflight", "exec")
        self.assertIn("$LockOut = $PreflightPy | & $PythonExe -", text)
        self.assertNotIn("& $PythonExe -c $PreflightPy", text)
        self.assertIn('os.environ["RASTISI_QA_DB_PATH"]', source)
        self.assertIn('"WINDOWS_MULTIPROC_LOCK_PASS"', source)
        self.assertIn("SQLITE_LOCKED_REASON_PROVEN:", source)

    def test_backup_is_owned_complete_verified_and_precedes_migration(self):
        text = SCRIPT.read_text(encoding="utf-8-sig")
        backup = text.index("if ($BackupExisting) {")
        self.assertLess(text.index("if ($MarkerContent -ne $MarkerToken)"), backup)
        self.assertLess(text.index("$PortListener.Start()"), backup)
        self.assertLess(backup, text.index("manage.py migrate --noinput"))
        self.assertIn("Copy-Item -LiteralPath $QaRoot -Destination $BackupRoot -Recurse", text)
        self.assertIn("Get-FileHash -LiteralPath $BackupFile -Algorithm SHA256", text)
        self.assertIn("$BackupExisting -and $Reset", text)
        self.assertIn('--seed-missing-samples', text)
        self.assertNotIn("Stop-Process", text)
