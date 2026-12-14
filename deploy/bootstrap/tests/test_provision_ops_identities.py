"""Regression tests for deploy/bootstrap/provision_ops_identities.py."""

import io
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "deploy" / "bootstrap"))
import provision_ops_identities as P  # noqa: E402


class FakeBackend(P.SystemBackend):
    def __init__(self, *, euid: int = 0):
        self._euid = euid
        self.users: dict[str, P.UserEntry] = {
            "rastisi": P.UserEntry("rastisi", 1001, 1001, "/bin/bash", "/home/rastisi"),
            "rastisi-deploy": P.UserEntry("rastisi-deploy", 1002, 1002, "/bin/bash", "/home/rastisi-deploy"),
        }
        self.groups: dict[str, P.GroupEntry] = {
            "rastisi": P.GroupEntry("rastisi", 1001, ()),
            "rastisi-deploy": P.GroupEntry("rastisi-deploy", 1002, ()),
        }
        self.extra_gids: dict[str, set[int]] = {}
        self.commands: list[list[str]] = []
        self._next_id = 900

    def euid(self) -> int:
        return self._euid

    def get_user(self, name: str):
        return self.users.get(name)

    def get_group(self, name: str):
        return self.groups.get(name)

    def get_user_gids(self, name: str, primary_gid: int) -> set[int]:
        gids = {primary_gid}
        for g in self.groups.values():
            if name in g.members:
                gids.add(g.gid)
        gids |= self.extra_gids.get(name, set())
        return gids

    def find_nologin_shell(self) -> str:
        return "/usr/sbin/nologin"

    def which(self, binary: str) -> str | None:
        return f"/usr/sbin/{binary}"

    def run(self, argv: list[str]) -> subprocess.CompletedProcess:
        self.commands.append(list(argv))
        if argv[0] == "groupadd":
            name = argv[-1]
            self._next_id += 1
            self.groups[name] = P.GroupEntry(name, self._next_id, ())
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[0] == "useradd":
            name = argv[-1]
            gid_name = argv[argv.index("--gid") + 1]
            shell = argv[argv.index("--shell") + 1]
            home = argv[argv.index("--home-dir") + 1]
            primary_gid = self.groups[gid_name].gid
            self._next_id += 1
            self.users[name] = P.UserEntry(name, self._next_id, primary_gid, shell, home)
            if "--groups" in argv:
                supp = argv[argv.index("--groups") + 1].split(",")
                for s in supp:
                    g = self.groups[s]
                    self.groups[s] = P.GroupEntry(g.name, g.gid, tuple(list(g.members) + [name]))
            return subprocess.CompletedProcess(argv, 0, "", "")
        return subprocess.CompletedProcess(argv, 1, "", "unexpected command")


class ProvisionOpsIdentitiesTests(unittest.TestCase):
    def test_dry_run_is_default_and_changes_nothing(self):
        be = FakeBackend(euid=1000)
        res = P.plan_and_apply(be, apply=False)
        self.assertEqual(res["mode"], "dry-run")
        self.assertEqual(res["executed_commands"], [])
        self.assertEqual(be.commands, [])
        self.assertEqual(len(res["planned_commands"]), 4)
        self.assertNotIn("rastisi-ops", be.users)
        self.assertNotIn("rastisi-owner-signer", be.users)

    def test_apply_requires_root(self):
        be = FakeBackend(euid=1000)
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("root", str(ctx.exception))
        self.assertEqual(be.commands, [])

    def test_apply_provisions_both_identities_with_exact_isolation_and_is_idempotent(self):
        be = FakeBackend(euid=0)
        res1 = P.plan_and_apply(be, apply=True)
        self.assertTrue(res1["compliant"])
        self.assertEqual(len(res1["executed_commands"]), 4)

        # Verify rastisi-ops
        w = be.get_user("rastisi-ops")
        wg = be.get_group("rastisi-ops")
        app = be.get_user("rastisi")
        self.assertIsNotNone(w)
        self.assertEqual(w.shell, "/usr/sbin/nologin")
        self.assertEqual(w.gid, wg.gid)
        self.assertEqual(be.get_user_gids("rastisi-ops", w.gid), {wg.gid, app.gid})

        # Verify rastisi-owner-signer has ZERO persistent supplementary groups
        s = be.get_user("rastisi-owner-signer")
        sg = be.get_group("rastisi-owner-signer")
        self.assertIsNotNone(s)
        self.assertEqual(s.shell, "/usr/sbin/nologin")
        self.assertEqual(s.gid, sg.gid)
        self.assertEqual(be.get_user_gids("rastisi-owner-signer", s.gid), {sg.gid})

        # Unrelated accounts untouched
        self.assertEqual(be.get_user("rastisi").shell, "/bin/bash")
        self.assertEqual(be.get_user("rastisi-deploy").shell, "/bin/bash")

        # Second run is a clean no-op
        be.commands.clear()
        res2 = P.plan_and_apply(be, apply=True)
        self.assertTrue(res2["compliant"])
        self.assertEqual(res2["planned_commands"], [])
        self.assertEqual(be.commands, [])

    def test_refuses_owner_signer_with_persistent_supplementary_group(self):
        be = FakeBackend(euid=0)
        P.plan_and_apply(be, apply=True)
        # Contaminate signer with supplementary group rastisi
        be.extra_gids["rastisi-owner-signer"] = {1001}
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("ZERO persistent supplementary groups", str(ctx.exception))

    def test_refuses_worker_with_login_shell(self):
        be = FakeBackend(euid=0)
        be.groups["rastisi-ops"] = P.GroupEntry("rastisi-ops", 950, ())
        be.users["rastisi-ops"] = P.UserEntry("rastisi-ops", 950, 950, "/bin/bash", "/nonexistent")
        be.groups["rastisi"] = P.GroupEntry("rastisi", 1001, ("rastisi-ops",))
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("unexpected shell", str(ctx.exception))

    def test_refuses_worker_missing_app_supplementary_group(self):
        be = FakeBackend(euid=0)
        be.groups["rastisi-ops"] = P.GroupEntry("rastisi-ops", 950, ())
        be.users["rastisi-ops"] = P.UserEntry("rastisi-ops", 950, 950, "/usr/sbin/nologin", "/nonexistent")
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("supplementary groups", str(ctx.exception))

    def test_refuses_web_user_in_worker_private_group(self):
        be = FakeBackend(euid=0)
        P.plan_and_apply(be, apply=True)
        wg = be.get_group("rastisi-ops")
        be.groups["rastisi-ops"] = P.GroupEntry(wg.name, wg.gid, ("rastisi",))
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("web account rastisi must not belong", str(ctx.exception))

    def test_refuses_orphan_group_with_existing_members(self):
        be = FakeBackend(euid=0)
        be.groups["rastisi-owner-signer"] = P.GroupEntry("rastisi-owner-signer", 960, ("rastisi",))
        with self.assertRaises(P.ProvisionError) as ctx:
            P.plan_and_apply(be, apply=True)
        self.assertIn("unexpected members", str(ctx.exception))

    def test_cli_json_dry_run_and_refusal_exit_code(self):
        be = FakeBackend(euid=1000)
        out = io.StringIO()
        with redirect_stdout(out):
            rc = P.main(["--json"], backend=be)
        self.assertEqual(rc, 0)
        payload = json.loads(out.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["mode"], "dry-run")

        err = io.StringIO()
        with redirect_stderr(err):
            rc2 = P.main(["--apply"], backend=be)
        self.assertEqual(rc2, 2)
        self.assertIn("REFUSED", err.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
