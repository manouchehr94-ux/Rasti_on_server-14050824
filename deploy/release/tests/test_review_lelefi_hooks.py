import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import review_lelefi_hooks as hooks


class ReviewHooks(unittest.TestCase):
    def test_signed_restore_binding_and_wrong_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            receipt=root/"receipt.json"
            info=dict(finished_at="2026-12-03T05:10:00Z",media_files=2)
            payload=json.dumps(info).encode()
            receipt.write_text(json.dumps({"payload":base64.b64encode(payload).decode()}))
            witness=root/"laptop-restore.json"
            witness.write_text("{}")
            proof=dict(kind="lelefi-isolated-restore-v1",run_id=hooks.RUN,inventory_sha256="b"*64,
                       receipt_payload_sha256=hashlib.sha256(payload).hexdigest(),
                       backup_started_at="2026-12-03T05:05:00Z",restore_finished_at="2026-12-03T05:15:00Z",
                       restored_migrations=267,media_files=2)
            fenced=dict(fenced_at="2026-12-03T05:00:00Z",inventory_sha256="b"*64)
            with (patch.object(hooks,"POLICY",root),patch.object(hooks,"REC",receipt),
                  patch.object(hooks,"verify_signed",return_value=proof),patch.object(hooks,"load",return_value=fenced),
                  patch.object(hooks,"read",side_effect=lambda p:p.read_bytes()),
                  patch.object(hooks.C,"Config"),patch.object(hooks.laptop_receipt,"verify",return_value=(True,"")),
                  patch.object(hooks,"stamp",return_value="2026-12-03T05:16:00Z")):
                hooks.restore()
                self.assertEqual(json.loads((root/"restore-verified.json").read_text())["backup_record_sha256"],
                                 hashlib.sha256(receipt.read_bytes()).hexdigest())
                proof["receipt_payload_sha256"]="0"*64
                with self.assertRaisesRegex(ValueError,"does not match"):
                    hooks.restore()

    def test_invalid_nginx_candidate_restores_exact_original_without_reload(self):
        with tempfile.TemporaryDirectory() as tmp:
            vhost=Path(tmp)/"site"
            vhost.write_bytes(b"old")
            with (patch.object(hooks,"VHOST",vhost),patch.object(hooks,"read",side_effect=lambda p:p.read_bytes()),
                  patch.object(hooks,"cmd",side_effect=RuntimeError("invalid candidate")) as command):
                with self.assertRaises(RuntimeError):
                    hooks.switch_vhost(hashlib.sha256(b"old").hexdigest(),b"new")
                self.assertEqual(vhost.read_bytes(),b"old")
                command.assert_called_once_with("/usr/sbin/nginx","-t")

    def test_fence_refuses_payment_activity_before_acl_change(self):
        with (patch.object(hooks,"candidate_checks"),patch.object(hooks,"acl",return_value=[]),
              patch.object(hooks,"save"),patch.object(hooks,"read",return_value=b"candidate"),
              patch.object(hooks,"switch_vhost"),patch.object(hooks,"cmd"),
              patch.object(hooks,"pending_payments",return_value="1"),
              patch.object(hooks,"sql") as sql,patch.object(hooks,"verify_fence") as live):
            with self.assertRaisesRegex(ValueError,"Payment"):
                hooks.fence()
            sql.assert_not_called()
            live.assert_not_called()


if __name__=="__main__":
    unittest.main()
