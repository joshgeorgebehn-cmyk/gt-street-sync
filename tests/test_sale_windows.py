import datetime as dt, json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sync


class SaleHold(unittest.TestCase):
    def run_with(self, windows, day):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"windows": windows}, f)
        old, sync.SALE_WINDOWS_FILE = sync.SALE_WINDOWS_FILE, f.name
        try:
            return sync.sale_hold("xforce", dt.date.fromisoformat(day))
        finally:
            sync.SALE_WINDOWS_FILE = old; os.unlink(f.name)

    def test_cutoff_is_a_day_before_the_supplier(self):
        w = [{"supplier": "xforce", "ends": "2026-12-07"}]
        self.assertFalse(self.run_with(w, "2026-12-05"))  # sale still copied
        self.assertFalse(self.run_with(w, "2026-12-06"))  # our last day at the sale price
        self.assertTrue(self.run_with(w, "2026-12-07"))   # supplier's last day: we are back to was price
        self.assertTrue(self.run_with(w, "2026-12-08"))
        self.assertFalse(self.run_with(w, "2026-12-30"))  # long over, hold released

    def test_other_supplier_and_empty(self):
        self.assertFalse(self.run_with([{"supplier": "lenso", "ends": "2026-12-07"}], "2026-12-07"))
        self.assertFalse(self.run_with([], "2026-12-07"))


if __name__ == "__main__":
    unittest.main()
