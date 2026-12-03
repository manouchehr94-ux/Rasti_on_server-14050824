"""Campaign state machine in a disposable filesystem, with injected host operations."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import review_campaign as c
from review_diagnostics import reason


class Campaign(unittest.TestCase):
    def exercise(self, failed=None, recovery_fails=False):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); policy=root/"policy"; policy.mkdir()
            state=root/"base/state"; state.mkdir(parents=True)
            released=root/"base/current"; released.mkdir()
            lock=state/"deploy.lock"; lock.touch()
            (state/"active.json").write_text(json.dumps({"sha":c.SOURCE}))
            (released/"release.json").write_text(json.dumps({"sha":c.SOURCE}))
            trace=[]
            phase=[None]

            def hooks(name):
                trace.append(name)
                if name==failed or (name=="recover" and recovery_fails):
                    raise subprocess.CalledProcessError(1, ["fixture"],stderr="REVIEW_ERROR fence alternate_ingress\npassword not published")

            def cmd(args, timeout):
                self.assertTrue((policy/"migration-intent").exists())
                hooks("activate")

            def publish(name, **detail):
                phase[0]=name
                trace.append((name,detail))

            with (patch.object(c,"POLICY",policy),patch.object(c,"BASE",state.parent),patch.object(c,"trusted"),
                  patch.object(c,"check_scope"),patch.object(c.os,"geteuid",return_value=0),
                  patch.object(c.sys,"argv",["campaign"]),patch.object(c,"hook",hooks),
                  patch.object(c,"command",cmd),patch.object(c,"verify_canonical"),
                  patch.object(c,"publish",publish)):
                if failed:
                    with self.assertRaises(subprocess.CalledProcessError):
                        c.main()
                else:
                    c.main()
            return trace,phase[0],(policy/"armed").exists()

    def test_success_phase_order(self):
        trace,phase,armed=self.exercise()
        self.assertEqual([x for x in trace if isinstance(x,str)],["preflight",*c.PHASES])
        self.assertEqual((phase,armed),("reopened",False))

    def test_all_phase_failures(self):
        for fault in ("preflight",*c.PHASES):
            with self.subTest(fault=fault):
                trace,phase,armed=self.exercise(fault)
                if fault=="preflight":
                    self.assertEqual((phase,armed),("refused",False))
                elif fault in ("fence","backup","restore","approve"):
                    self.assertEqual((phase,armed),("recovered",True))
                    self.assertIn("recover",trace)
                    self.assertNotIn("activate",trace)
                else:
                    self.assertEqual((phase,armed),("failed",True))
                    self.assertNotIn("recover",trace)

    def test_failed_recovery_is_visible(self):
        trace,phase,armed=self.exercise("fence",True)
        self.assertEqual((phase,armed),("failed",True))
        self.assertIn("recovery_diagnostic",trace[-1][1])
        self.assertNotIn("password",str(trace))

    def test_systemd_cleanup_runs_once_after_interruption(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/"armed").touch()
            (root/"started").touch()
            journal=root/"journal.json"
            journal.write_text('{"phase":"backup"}')
            calls=[]
            with (patch.object(c,"POLICY",root),patch.object(c,"JOURNAL",journal),
                  patch.object(c.os,"geteuid",return_value=0),
                  patch.object(c,"hook",calls.append),patch.object(c,"publish")):
                c.stop_post()
                c.stop_post()
            self.assertEqual(calls,["recover"])
            self.assertTrue((root/"recovery-intent").exists())

    def test_systemd_cleanup_refuses_after_migration_intent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("armed","started","migration-intent"):
                (root/name).touch()
            with (patch.object(c,"POLICY",root),patch.object(c.os,"geteuid",return_value=0),
                  patch.object(c,"hook") as hook):
                c.stop_post()
            hook.assert_not_called()

    def test_diagnostics_drop_untrusted_output(self):
        self.assertEqual(reason(subprocess.CalledProcessError(5,["secret"],stderr="raw secret"),"fence"),
                         "REVIEW_ERROR fence exit_5")
        self.assertEqual(reason(subprocess.TimeoutExpired(["secret"],1),"fence"),"REVIEW_ERROR fence timeout")


if __name__=="__main__":
    unittest.main()
