"""Filesystem recovery fixture using the real hook and injected host commands."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import review_lelefi_hooks as h


class RecoverHook(unittest.TestCase):
    def exercise(self, fail_public, already_original=False):
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp); policy=work/"policy"; policy.mkdir()
            fence=work/"fence"; (fence/"evidence").mkdir(parents=True)
            releases=work/"releases"; old=releases/"old"; old.mkdir(parents=True)
            (work/"current").symlink_to(old)
            (work/"state").mkdir()
            (work/"state/deploy.lock").touch()
            (work/"state/active.json").write_text(json.dumps({"current":"old","sha":h.SOURCE}))
            (old/"release.json").write_text(json.dumps({"sha":h.SOURCE}))
            for name in ("started","armed"):
                (policy/name).write_text(h.RUN)
            baseline=[dict(role="PUBLIC",grantor=h.DB,grantable=False)]
            (policy/"baseline-connect.json").write_text(json.dumps(baseline))
            marker=fence/"closed.json"
            marker.write_text(json.dumps(dict(run_id=h.RUN,target=h.TARGET)))
            (fence/"evidence/ingress.json").write_text(json.dumps({"public_hosts":["rastisi.ir"]}))
            (work/"rastisi.original.conf").write_bytes(b"old")
            (work/"rastisi.maintenance.conf").write_bytes(b"maintenance")
            site=work/"vhost"; site.write_bytes(b"old" if already_original else b"maintenance")
            trace=[]; acl=[]
            def sql(query):
                if query.startswith("BEGIN"):
                    acl.extend(baseline)
                    trace.append("acl restored")
                    return ""
                return '{"count":267,"target":0}'
            def cmd(*args,**kw):
                if args[0].endswith("curl"):
                    trace.append("loopback" if "--resolve" in args else "public")
                    if site.read_bytes() == b"maintenance" or (fail_public and "--resolve" not in args):
                        return "503"
                    return "200"
                trace.append(tuple(args[1:]))
                return "active"
            def switch(expected, raw):
                self.assertEqual(hashlib.sha256(site.read_bytes()).hexdigest(),expected)
                trace.append(("vhost",raw))
                site.write_bytes(raw)
            with (patch.object(h,"BASE",work),patch.object(h,"POLICY",policy),
                  patch.object(h,"INVENTORY",fence/"inventory.json"),patch.object(h,"VHOST",site),
                  patch.object(h,"CANDIDATE_DIR",work),patch.object(h,"read",side_effect=lambda p:p.read_bytes()),
                  patch.object(h,"ORIGINAL",hashlib.sha256(b"old").hexdigest()),
                  patch.object(h,"CANDIDATE",hashlib.sha256(b"maintenance").hexdigest()),
                  patch.object(h,"acl",side_effect=lambda:list(acl)),patch.object(h,"sql",sql),
                  patch.object(h,"cmd",cmd),patch.object(h,"switch_vhost",switch),
                  patch.object(h.pwd,"getpwnam",return_value=SimpleNamespace(pw_uid=(work/"state/deploy.lock").stat().st_uid)),
                  patch.object(h,"app",return_value='{"ok":true}'),patch.object(h,"require",side_effect=h.require)):
                if fail_public:
                    with self.assertRaisesRegex(ValueError,"public acceptance"):
                        h.recover()
                else:
                    h.recover()
            self.assertTrue((policy/"armed").exists())
            self.assertTrue((fence/("closed.recovered-"+h.RUN+".json")).exists())
            self.assertEqual(site.read_bytes(),b"maintenance" if fail_public else b"old")
            if already_original:
                self.assertLess(trace.index(("reload", "nginx.service")), trace.index("loopback"))
            else:
                self.assertLess(trace.index(("vhost", b"old")), trace.index("loopback"))
            self.assertEqual((policy/"recovered.json").exists(),not fail_public)

    def test_scoped_recovery(self):
        self.exercise(False)

    def test_reload_when_original_config_is_already_on_disk(self):
        self.exercise(False, already_original=True)

    def test_public_failure_reapplies_maintenance(self):
        self.exercise(True)


if __name__=="__main__":
    unittest.main()
