from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import review_campaign as campaign


class CampaignTests(unittest.TestCase):
    def test_runs_in_order_and_reopens_only_after_canonical_activation(self):
        actions = []
        with tempfile.TemporaryDirectory() as tmp:
            policy = Path(tmp)
            (policy / "armed").touch()
            with (patch.object(campaign, "POLICY", policy),
                  patch.object(campaign, "publish", actions.append),
                  patch.object(campaign, "hook", lambda name: actions.append("hook:" + name)),
                  patch.object(campaign, "verify_canonical", lambda: actions.append("canonical")),
                  patch.object(campaign, "command", lambda args, timeout: actions.append(args[-2:]))):
                campaign.sequence()
            self.assertFalse((policy / "armed").exists())
        self.assertEqual(actions, [
            "fence", "hook:fence", "backup", "hook:backup", "restore", "hook:restore",
            "approve", "hook:approve", "activate", ["--run-id", campaign.RUN], "canonical",
            "accept", "hook:accept", "reopen", "canonical", "hook:reopen", "canonical", "reopened",
        ])

    def test_any_phase_failure_keeps_arm_and_does_not_continue(self):
        for blocked in campaign.PHASES:
            with self.subTest(blocked=blocked), tempfile.TemporaryDirectory() as tmp:
                policy = Path(tmp)
                (policy / "armed").touch()
                phases = []

                def hook(name):
                    if name == blocked:
                        raise ValueError("fixture refused")

                def activation(*args):
                    hook("activate")

                with (patch.object(campaign, "POLICY", policy),
                      patch.object(campaign, "publish", phases.append),
                      patch.object(campaign, "hook", hook),
                      patch.object(campaign, "verify_canonical"),
                      patch.object(campaign, "command", activation)):
                    with self.assertRaises(ValueError):
                        campaign.sequence()
                self.assertEqual(phases[-1], blocked)
                self.assertTrue((policy / "armed").exists())

    def test_already_started_never_runs_preflight_or_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = Path(tmp)
            (policy / "started").touch()
            with (patch.object(campaign, "POLICY", policy),
                  patch.object(campaign.os, "geteuid", return_value=0),
                  patch.object(campaign.sys, "argv", ["review_campaign.py"]),
                  patch.object(campaign, "trusted"),
                  patch.object(campaign, "hook") as hook):
                with self.assertRaisesRegex(ValueError, "already started"):
                    campaign.main()
            hook.assert_not_called()


if __name__ == "__main__":
    unittest.main()
