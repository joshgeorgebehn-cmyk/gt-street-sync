import os, sys, unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("SHOPIFY_STORE", "x.myshopify.com")
import shipping_weights as sw


def node(vid, ptype, value=None, unit="KILOGRAMS", pid="P1"):
    w = None if value is None else {"value": value, "unit": unit}
    return {"id": vid, "product": {"id": pid, "productType": ptype}, "inventoryItem": {"measurement": {"weight": w}}}


class Targets(unittest.TestCase):
    def test_wheels_always_15kg(self):
        self.assertEqual(sw.target("Wheels", 0), 15.0)
        self.assertEqual(sw.target("Wheels", 9), 15.0)
        self.assertIsNone(sw.target("Wheels", 15.0))

    def test_other_types_only_filled_when_empty(self):
        self.assertEqual(sw.target("Snorkel", 0), 8)
        self.assertIsNone(sw.target("Snorkel", 4))
        self.assertIsNone(sw.target("Unknown type", 0))

    def test_units_converted(self):
        self.assertAlmostEqual(sw.kg({"value": 15000, "unit": "GRAMS"}), 15.0)
        self.assertEqual(sw.kg(None), 0.0)

    def test_plan_groups_by_product(self):
        p = sw.plan([node("V1", "Wheels", 0), node("V2", "Wheels", 15000, "GRAMS"), node("V3", "Wheel Bolt", None, pid="P2"),
                     node("V4", "Suspension", 4)])
        self.assertEqual(list(p), ["P1", "P2"])
        self.assertEqual([v["id"] for v in p["P1"]], ["V1"])
        self.assertEqual(p["P2"][0]["inventoryItem"]["measurement"]["weight"], {"value": 1, "unit": "KILOGRAMS"})


class Run(unittest.TestCase):
    def test_dry_run_writes_nothing(self):
        calls = []
        with mock.patch.object(sw, "variants", return_value=iter([node("V1", "Wheels", 0)])), \
             mock.patch.object(sw, "DRY_RUN", True), mock.patch.object(sw, "gql", side_effect=lambda q, v: calls.append(v)):
            lines, errors = sw.run()
        self.assertEqual(calls, []); self.assertIn("would be set: 1", "\n".join(lines))

    def test_live_batches_of_100(self):
        calls = []
        nodes = [node(f"V{i}", "Wheels", 0) for i in range(250)]
        with mock.patch.object(sw, "variants", return_value=iter(nodes)), mock.patch.object(sw, "DRY_RUN", False), \
             mock.patch.object(sw, "gql", side_effect=lambda q, v: calls.append(v) or {"productVariantsBulkUpdate": {"userErrors": []}}):
            sw.run()
        self.assertEqual([len(c["v"]) for c in calls], [100, 100, 50])


if __name__ == "__main__":
    unittest.main()
