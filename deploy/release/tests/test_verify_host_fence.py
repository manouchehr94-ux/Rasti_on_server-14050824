import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "offline_controls"))
import verify_host_fence as v


class HostFenceTests(unittest.TestCase):
    def setUp(self):
        self.run = "20261220T122615Z-bb85d56a"
        self.target = "a" * 40
        self.release = "20261220T122616Z-" + self.target[:12]
        self.inv = dict(schema=1, run_id=self.run, target=self.target, source="b"*40,
                        release=self.release, database=v.DB, service=v.WEB,
                        base_dir=str(v.BASE), nginx_sites={x:"c"*64 for x in v.SITES},
                        nginx_effective_sha256="d"*64, gate_sha256="e"*64,
                        public_hosts=["rastisi.ir","www.rastisi.ir","thermco.ir","platformadmins.rastisi.ir"],
                        external_evidence={x:{} for x in v.SECTIONS})
        self.row = dict(id=1,status="pending",provider="zibal",has_payment_id=False,has_session=True)
        self.state = dict(orders=0,reconciliation=0,webhook=0,sms_unresolved=0,pending=[self.row])
        self.proof = dict(reviewed_unpaid=[dict(id=1,provider="zibal",outcome="expired-unpaid")])

    def test_exact_inventory(self):
        v.validate_inventory(self.inv,self.run)

    def test_inventory_missing_thermco(self):
        self.inv["public_hosts"].remove("thermco.ir")
        with self.assertRaises(ValueError):
            v.validate_inventory(self.inv,self.run)

    def test_inventory_wrong_target_or_scope(self):
        for key,val in (("target","c"*40),("database","other"),("run_id","wrong")):
            with self.subTest(key=key), self.assertRaises(ValueError):
                v.validate_inventory({**self.inv,key:val},self.run)

    def test_response_must_identify_this_run(self):
        self.assertTrue(v.fenced_response(f"HTTP/2 503\r\nX-RastiSi-Fence: {self.run}\r\n".encode(),self.run))
        for raw in (b"HTTP/2 503\r\n", b"HTTP/2 200\r\nX-RastiSi-Fence: bad\r\n",
                    b"HTTP/2 503\r\nX-RastiSi-Fence: old\r\n"):
            self.assertFalse(v.fenced_response(raw,self.run))

    def test_verified_expired_snapshot(self):
        self.assertTrue(v.payment_snapshot_ok(self.state,self.proof))

    def test_unmatched_old_or_new_payment_refused(self):
        self.assertFalse(v.payment_snapshot_ok(self.state,{"reviewed_unpaid":[]}))
        self.state["pending"].append({**self.row,"id":2})
        self.assertFalse(v.payment_snapshot_ok(self.state,self.proof))

    def test_other_sources_and_payment_id_refused(self):
        for key in ("orders","reconciliation","webhook","sms_unresolved"):
            self.assertFalse(v.payment_snapshot_ok({**self.state,key:1},self.proof))
        self.row["has_payment_id"]=True
        self.assertFalse(v.payment_snapshot_ok(self.state,self.proof))

    def test_paid_or_duplicate_witness_refused(self):
        self.proof["reviewed_unpaid"][0]["outcome"]="paid"
        self.assertFalse(v.payment_snapshot_ok(self.state,self.proof))
        self.proof["reviewed_unpaid"][0]["outcome"]="expired-unpaid"
        self.proof["reviewed_unpaid"]*=2
        self.assertFalse(v.payment_snapshot_ok(self.state,self.proof))

    def historical_case(self):
        self.row.update(historical_eligible=True, snapshot_sha256="b"*64)
        item = dict(id=1, provider="zibal", disposition="unresolved-historical-carry-forward",
                    snapshot_sha256="b"*64)
        self.proof = dict(reviewed_unpaid=[], historical_carry_forward=[item],
                          historical_finance_schema_reviewed=True,
                          historical_callback_recovery_reviewed=True,
                          historical_unresolved_risk_accepted=True,
                          recovery_plan_ref="recovery.txt", references=[{"file": "recovery.txt"}])
        self.inv.update(migration_level="DESTRUCTIVE",
                        historical_payment_policy="carry-forward-paid-invoice-v1",
                        migrations=["cart.0010_example", "stores.0021_example"])

    def test_explicit_historical_carry_forward(self):
        self.historical_case()
        self.assertTrue(v.payment_snapshot_ok(self.state, self.proof))
        self.assertTrue(v.historical_scope_ok(self.inv, self.proof))
        obs = v.Observer()
        self.proof.update(callbacks_reviewed=True, sms_payments_reviewed=True, new_checkout_prevented=True)
        with patch.object(obs, "witness", return_value=self.proof), patch.object(obs, "payment_state", return_value=self.state):
            self.assertEqual(obs.payments(self.inv), self.proof["historical_carry_forward"])
            del self.inv["historical_payment_policy"]
            with self.assertRaises(ValueError):
                obs.payments(self.inv)

    def test_historical_requires_identical_eligible_pending_and_exact_ids(self):
        self.historical_case()
        for field, val in (("historical_eligible", False), ("snapshot_sha256", "d"*64),
                           ("status", "requires_action"), ("has_payment_id", True),
                           ("has_session", False), ("provider", "other")):
            with self.subTest(field=field):
                changed = {**self.row, field: val}
                self.assertFalse(v.payment_snapshot_ok({**self.state, "pending": [changed]}, self.proof))
        for rows in ([], [self.row, {**self.row, "id": 2}], [self.row, self.row]):
            self.assertFalse(v.payment_snapshot_ok({**self.state, "pending": rows}, self.proof))
        self.proof["reviewed_unpaid"] = [dict(id=1, provider="zibal", outcome="confirmed-unpaid")]
        self.assertFalse(v.payment_snapshot_ok(self.state, self.proof))

    def test_historical_does_not_infer_provider_outcome_or_exempt_other_tables(self):
        self.historical_case()
        self.proof["historical_carry_forward"][0]["disposition"] = "confirmed-unpaid"
        self.assertFalse(v.payment_snapshot_ok(self.state, self.proof))
        self.proof["historical_carry_forward"][0]["disposition"] = "unresolved-historical-carry-forward"
        for key in ("orders", "reconciliation", "webhook", "sms_unresolved"):
            self.assertFalse(v.payment_snapshot_ok({**self.state, key: 1}, self.proof))

    def test_historical_scope_rolls_closed_on_missing_review_or_finance_migrations(self):
        self.historical_case()
        for key in ("historical_finance_schema_reviewed", "historical_callback_recovery_reviewed",
                    "historical_unresolved_risk_accepted", "recovery_plan_ref"):
            self.assertFalse(v.historical_scope_ok(self.inv, {**self.proof, key: None}))
        self.assertFalse(v.historical_scope_ok(self.inv, {**self.proof, "references": []}))
        for plan in ([], ["billing.0001_initial"], ["stores.0021_example", "orders.0010_example"]):
            self.assertFalse(v.historical_scope_ok({**self.inv, "migrations": plan}, self.proof))
        self.assertFalse(v.historical_scope_ok({**self.inv, "migration_level": "REVIEW"}, self.proof))

    def review_content_case(self):
        self.historical_case()
        self.inv.update(migration_level="REVIEW", historical_payment_policy=v.REVIEW_CONTENT_POLICY,
                        source=v.REVIEW_CONTENT_SOURCE, migrations=list(v.REVIEW_CONTENT_PLAN),
                        lock_sha256=v.REVIEW_CONTENT_LOCK_SHA256, manifest_sha256="c"*64,
                        tree_sha="d"*40, artifact_sha256="e"*64)
        self.proof.update(callbacks_reviewed=True, sms_payments_reviewed=True, new_checkout_prevented=True)

    def test_content_review_scope_is_exact_and_keeps_other_scope_disjoint(self):
        self.review_content_case()
        self.assertTrue(v.historical_scope_ok(self.inv, self.proof))
        for key, value in (
            ("source", "f"*40), ("migration_level", "DESTRUCTIVE"),
            ("historical_payment_policy", "carry-forward-paid-invoice-v1"),
            ("historical_payment_policy", "carry-forward-paid-invoice-content-review-v1"),
            ("lock_sha256", "7c34702e9c6a7105fcba5262b47042ec083372c6173c53073fee5f7db26f6959"),
            ("migrations", list(v.REVIEW_CONTENT_PLAN) + ["billing.0001_initial"]),
            ("migrations", list(reversed(v.REVIEW_CONTENT_PLAN))),
            ("migrations", list(v.REVIEW_CONTENT_PLAN)[1:]),
            ("lock_sha256", "f"*64), ("manifest_sha256", None),
        ):
            with self.subTest(key=key, value=value):
                self.assertFalse(v.historical_scope_ok({**self.inv, key: value}, self.proof))
        for key in ("historical_finance_schema_reviewed", "historical_callback_recovery_reviewed",
                    "historical_unresolved_risk_accepted", "recovery_plan_ref"):
            self.assertFalse(v.historical_scope_ok(self.inv, {**self.proof, key: None}))

    def test_content_review_checks_export_every_time_and_still_checks_exact_payment_snapshot(self):
        self.review_content_case()
        obs = v.Observer()
        with patch.object(obs, "witness", return_value=self.proof), \
                patch.object(obs, "payment_state", return_value=self.state), \
                patch.object(v, "review_content_export_ok", return_value=True) as exported:
            for preflight in (True, False):
                self.assertEqual(obs.payments(self.inv, preflight=preflight), self.proof["historical_carry_forward"])
            self.assertEqual(exported.call_count, 2)
            self.row["snapshot_sha256"] = "f"*64
            with self.assertRaises(ValueError):
                obs.payments(self.inv)
            self.row["snapshot_sha256"] = "b"*64
            exported.return_value = False
            with self.assertRaisesRegex(ValueError, "application export differs"):
                obs.payments(self.inv)

    def test_review_manifest_pins_entire_production_export_not_just_migrations(self):
        self.review_content_case()
        files = {"app/manage.py": "a"*64, "app/apps/billing/services.py": "b"*64}
        manifest = dict(schema=1, sha=self.inv["target"], from_sha=self.inv["source"],
                        tree_sha=self.inv["tree_sha"], lock_sha256=self.inv["lock_sha256"],
                        migration_report={"level": "REVIEW"}, files=files)
        pin = v.digest(json.dumps(files, sort_keys=True, separators=(",", ":")).encode())
        with patch.object(v, "REVIEW_CONTENT_APP_SHA256", pin):
            self.assertTrue(v.reviewed_content_manifest_ok(self.inv, manifest))
            self.assertTrue(v.reviewed_content_manifest_ok(self.inv, {**manifest,
                "files": {**files, "wheelhouse/x.whl": "c"*64}}))
            for changed in ({**files, "app/apps/billing/services.py": "c"*64},
                            {**files, "app/extra.py": "c"*64}, {"app/manage.py": "a"*64}):
                self.assertFalse(v.reviewed_content_manifest_ok(self.inv, {**manifest, "files": changed}))
            for key in ("sha", "from_sha", "tree_sha", "lock_sha256"):
                self.assertFalse(v.reviewed_content_manifest_ok(self.inv, {**manifest, key: "f"*40}))
            self.assertFalse(v.reviewed_content_manifest_ok(self.inv, {**manifest,
                "migration_report": {"level": "DESTRUCTIVE"}}))

    def test_review_export_checks_manifest_pin_and_actual_files(self):
        import tempfile
        self.review_content_case()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            release = base / "releases" / self.release
            release.mkdir(parents=True)
            manifest = {"schema": 1, "sha": self.target}
            raw = json.dumps(manifest).encode()
            (release / "release-manifest.json").write_bytes(raw)
            self.inv["manifest_sha256"] = v.digest(raw)
            meta = {"sha": self.target, "from_sha": self.inv["source"],
                    "tree_sha": self.inv["tree_sha"], "lock_sha256": self.inv["lock_sha256"],
                    "artifact_sha256": self.inv["artifact_sha256"], "manifest_sha256": self.inv["manifest_sha256"]}
            (release / "release.json").write_text(json.dumps(meta))
            engine = Mock()
            engine.verify_active_release_manifest.return_value = []
            with patch.object(v, "BASE", base), patch.object(v, "trusted"), \
                    patch.object(v, "reviewed_content_manifest_ok", return_value=True), \
                    patch.dict(sys.modules, {"rastisi_release": engine}):
                self.assertTrue(v.review_content_export_ok(self.inv))
                engine.verify_active_release_manifest.assert_called_once_with(release, meta,
                    expected_manifest_sha256=self.inv["manifest_sha256"])
                engine.verify_active_release_manifest.return_value = ["manifest_corrupt:app/x.py"]
                self.assertFalse(v.review_content_export_ok(self.inv))
                self.inv["manifest_sha256"] = "f"*64
                self.assertFalse(v.review_content_export_ok(self.inv))

    def test_missing_inventory_fails(self):
        with patch.object(v.os,"geteuid",return_value=0),patch.object(v,"read",side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                v.verify(self.run,"f"*64,"before-migration")

    def test_bad_inventory_hash_fails(self):
        with patch.object(v.os,"geteuid",return_value=0),patch.object(v,"read",return_value=json.dumps(self.inv).encode()):
            with self.assertRaises(ValueError):
                v.verify(self.run,"f"*64,"before-migration")


if __name__ == "__main__":
    unittest.main()
