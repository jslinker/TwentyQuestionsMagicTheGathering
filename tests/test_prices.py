import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from pipeline import compact_card, usd_price


class PriceSnapshotTests(unittest.TestCase):
    def test_lowest_usd_quote_across_available_finishes(self):
        self.assertEqual(usd_price({"prices": {"usd": "1.50", "usd_foil": "0.99", "usd_etched": "2.00"}}), 0.99)

    def test_unknown_price_stays_unknown_and_does_not_use_other_currencies(self):
        self.assertIsNone(usd_price({"prices": {"usd": None, "eur": "0.50", "tix": "0.1"}}))
        self.assertIsNone(usd_price({}))

    def test_zero_and_exact_dollar_prices_are_preserved(self):
        self.assertEqual(usd_price({"prices": {"usd": "0.00"}}), 0)
        self.assertEqual(usd_price({"prices": {"usd": "1.00"}}), 1)

    def test_invalid_quotes_are_not_included(self):
        self.assertIsNone(usd_price({"prices": {"usd": "NaN", "usd_foil": "-1", "usd_etched": "invalid"}}))

    def test_browser_bundle_contains_the_price_snapshot(self):
        self.assertEqual(compact_card({"name": "Test", "prices": {"usd": "0.25"}})["price_usd"], 0.25)


if __name__ == "__main__":
    unittest.main()
