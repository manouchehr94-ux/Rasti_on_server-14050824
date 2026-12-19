"""Regression coverage for stable, complete weighted module sharding."""
import unittest
from unittest.mock import patch

import test_gate


class WeightedShardTests(unittest.TestCase):
    def tearDown(self):
        test_gate._weighted_test_shards.cache_clear()

    def test_exact_module_partition_balanced_and_order_independent(self):
        counts = {"a": 140, "b": 130, "c": 120, "d": 110,
                  "e": 100, "f": 70, "g": 40, "h": 0}
        shards = test_gate.balance_test_modules(counts, 3)
        self.assertEqual(shards, test_gate.balance_test_modules(dict(reversed(list(counts.items()))), 3))
        self.assertCountEqual([m for shard in shards for m in shard], counts)
        loads = [sum(counts[m] for m in shard) for shard in shards]
        self.assertGreaterEqual(min(loads), 200)
        self.assertLessEqual(max(loads) - min(loads), 40)

    def test_opt_in_strategy_discovers_counts_and_preserves_every_module(self):
        counts = {"pkg.tests.a": 4, "pkg.tests.b": 3, "pkg.tests.c": 2, "pkg.tests.d": 1}
        ids = [f"{module}.Case.test_{i}" for module, n in counts.items() for i in range(n)]
        tier = {"shard_package": "pkg", "shard_strategy": "test_count", "shard_total": 2}
        with patch.object(test_gate, "discover_package_test_modules", return_value=sorted(counts)), \
             patch.object(test_gate, "discover_expected_test_ids", return_value=(ids, counts, None)) as discover:
            shards = [test_gate.resolve_labels(dict(tier, shard_index=i)) for i in range(2)]
        discover.assert_called_once()
        self.assertCountEqual([m for shard in shards for m in shard], counts)
        self.assertEqual([sum(counts[m] for m in shard) for shard in shards], [5, 5])

    def test_discovery_errors_missing_modules_or_duplicate_identities_fail_closed(self):
        modules = ("a", "b")
        for result in (([], {}, "import failure"), (["a.t"], {"a": 1}, None),
                       (["a.t"], {"a": 1, "b": 1}, None)):
            test_gate._weighted_test_shards.cache_clear()
            with patch.object(test_gate, "discover_expected_test_ids", return_value=result):
                with self.assertRaises(ValueError):
                    test_gate._weighted_test_shards(".", modules, 2)

    def test_legacy_round_robin_is_unchanged(self):
        tier = {"shard_package": "pkg", "shard_total": 2, "shard_index": 1}
        with patch.object(test_gate, "discover_package_test_modules", return_value=["a", "b", "c", "d"]):
            self.assertEqual(test_gate.resolve_labels(tier), ["b", "d"])

    def test_unknown_strategy_is_rejected(self):
        tier = {"shard_package": "pkg", "shard_total": 2, "shard_index": 1, "shard_strategy": "typo"}
        with patch.object(test_gate, "discover_package_test_modules", return_value=["a"]):
            with self.assertRaises(ValueError):
                test_gate.resolve_labels(tier)
