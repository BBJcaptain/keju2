"""Parsers and fetchers of the data sources, offline.

The fixtures are SYNTHETIC: small payloads in the shape each parser reads (field names taken from the parser code), not recordings of the
live services. They prove what the parser does with a good payload, a missing item, an out of range value and garbage. They cannot prove
that a service still sends this shape; the health file and data/quality.json show that in production.
python3 -m unittest discover -s tests
"""
import os, sys, types, unittest
from unittest import mock
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import fetch_gold_prices as F


def uob(items):
    return {"types": items}


ACB = {"description": "ACB", "unit": "100 GM", "bankBuy": "20234", "bankSell": "20572"}
CTB = {"description": "CTB", "unit": "1 KILOBAR", "bankBuy": "202353", "bankSell": "204891"}
GSA = {"description": "GSA", "unit": "1 GM", "bankBuy": "155.00", "bankSell": "158.00"}


class UobParser(unittest.TestCase):
    def test_good_payload(self):
        r = F.parse_uob_payload(uob([ACB, CTB, GSA]))
        self.assertTrue(r["success"])
        self.assertEqual(r["prices"], {"100g_cast_buy": 20234.0, "100g_cast_sell": 20572.0, "1kg_cast_buy": 202353.0, "1kg_cast_sell": 204891.0,
                                       "gsa_buy": 155.0, "gsa_sell": 158.0})

    def test_gsa_is_optional(self):
        r = F.parse_uob_payload(uob([ACB, CTB]))
        self.assertTrue(r["success"])
        self.assertIsNone(r["prices"]["gsa_buy"]); self.assertIsNone(r["prices"]["gsa_sell"])

    def test_gsa_with_zero_price_is_ignored(self):
        r = F.parse_uob_payload(uob([ACB, CTB, dict(GSA, bankBuy="0")]))
        self.assertTrue(r["success"]); self.assertIsNone(r["prices"]["gsa_sell"])

    def test_missing_bar_is_a_failure_that_says_which(self):
        r = F.parse_uob_payload(uob([ACB]))
        self.assertFalse(r["success"]); self.assertIn("Cast found: False", r["error"]); self.assertEqual(r["prices"], {})

    def test_description_and_unit_matching_ignore_case(self):
        r = F.parse_uob_payload(uob([dict(ACB, description="acb", unit="100 gm"), dict(CTB, unit="1 Kilobar")]))
        self.assertTrue(r["success"])

    def test_an_unparsable_item_is_skipped_not_fatal(self):
        r = F.parse_uob_payload(uob([dict(ACB, bankBuy="n/a"), ACB, CTB]))
        self.assertTrue(r["success"])

    def test_garbage(self):
        self.assertFalse(F.parse_uob_payload({})["success"])
        self.assertFalse(F.parse_uob_payload(None)["success"])
        self.assertFalse(F.parse_uob_payload({"types": "x"})["success"])


class CnbcParser(unittest.TestCase):
    def test_quote_strip(self):
        r = F.parse_cnbc_html('<html><span class="QuoteStrip-lastPrice">4,983.12</span></html>')
        self.assertEqual(r, {"success": True, "price": 4983.12, "source": "CNBC"})

    def test_class_name_fallback(self):
        r = F.parse_cnbc_html('<span class="Quote-last-price">3,901.5</span>')
        self.assertTrue(r["success"]); self.assertEqual(r["price"], 3901.5)

    def test_meta_fallback(self):
        r = F.parse_cnbc_html('<meta property="og:description" content="Gold $4,100.25 up 0.3%">')
        self.assertTrue(r["success"]); self.assertEqual(r["price"], 4100.25)

    def test_out_of_range_is_rejected(self):
        r = F.parse_cnbc_html('<span class="QuoteStrip-lastPrice">12.5</span>')
        self.assertFalse(r["success"]); self.assertEqual(r["price"], 0)
        self.assertFalse(F.parse_cnbc_html('<span class="QuoteStrip-lastPrice">99,999</span>')["success"])

    def test_no_price_on_the_page(self):
        self.assertFalse(F.parse_cnbc_html("<html><body>maintenance</body></html>")["success"])
        self.assertFalse(F.parse_cnbc_html(b"")["success"])


class GoldpriceParser(unittest.TestCase):
    def test_usd_item(self):
        r = F.parse_goldprice_payload({"items": [{"curr": "USD", "xauPrice": 4983.2075}]})
        self.assertEqual(r, {"success": True, "price": 4983.2075, "source": "GoldPrice.org"})

    def test_other_currency_or_range_gives_none(self):
        self.assertIsNone(F.parse_goldprice_payload({"items": [{"curr": "EUR", "xauPrice": 4000}]}))
        self.assertIsNone(F.parse_goldprice_payload({"items": [{"curr": "USD", "xauPrice": 12}]}))
        self.assertIsNone(F.parse_goldprice_payload({}))


class FxParsers(unittest.TestCase):
    def test_exchangerate_api(self):
        r = F.parse_exchangerate_payload({"result": "success", "rates": {"SGD": 1.2659, "EUR": 0.92}})
        self.assertTrue(r["success"]); self.assertEqual(r["rate"], 1.2659); self.assertEqual(r["rates"]["EUR"], 0.92)

    def test_exchangerate_api_failures(self):
        self.assertFalse(F.parse_exchangerate_payload({"result": "error"})["success"])
        self.assertFalse(F.parse_exchangerate_payload({"result": "success", "rates": {"SGD": 9.9}})["success"])
        self.assertFalse(F.parse_exchangerate_payload({"result": "success", "rates": {}})["success"])
        self.assertFalse(F.parse_exchangerate_payload(None)["success"])

    def test_frankfurter(self):
        self.assertEqual(F.parse_frankfurter_payload({"rates": {"SGD": 1.2639}}), {"success": True, "rate": 1.2639, "source": "Frankfurter"})
        self.assertFalse(F.parse_frankfurter_payload({"rates": {"SGD": 0.5}})["success"])
        self.assertFalse(F.parse_frankfurter_payload({})["success"])


class Fetchers(unittest.TestCase):
    """The network wrappers turn any failure into a failure dict and never raise."""
    def test_network_error_becomes_a_failure(self):
        import requests
        with mock.patch.object(F.requests, "get", side_effect=requests.exceptions.ConnectionError("down")):
            self.assertFalse(F.fetch_uob_prices()["success"])
            self.assertFalse(F.fetch_cnbc_gold()["success"])
            self.assertFalse(F.fetch_exchangerate_api_usdsgd()["success"])
            self.assertFalse(F.fetch_frankfurter_usdsgd()["success"])

    def test_wrapper_passes_the_payload_to_the_parser(self):
        resp = mock.Mock(); resp.raise_for_status.return_value = None; resp.json.return_value = uob([ACB, CTB, GSA])
        with mock.patch.object(F.requests, "get", return_value=resp):
            self.assertTrue(F.fetch_uob_prices()["success"])
        resp.json.return_value = {"rates": {"SGD": 1.3}}
        with mock.patch.object(F.requests, "get", return_value=resp):
            self.assertEqual(F.fetch_frankfurter_usdsgd()["rate"], 1.3)

    def test_html_error_page_is_a_json_failure_for_uob(self):
        resp = mock.Mock(); resp.raise_for_status.return_value = None; resp.json.side_effect = ValueError("not json")
        with mock.patch.object(F.requests, "get", return_value=resp):
            r = F.fetch_uob_prices()
        self.assertFalse(r["success"]); self.assertEqual(r["prices"], {})


class FakeTicker:
    def __init__(self, last=None, closes=None, boom=False):
        self.last, self.closes, self.boom = last, closes, boom
    @property
    def fast_info(self):
        if self.boom:
            raise RuntimeError("fast_info broke")
        return types.SimpleNamespace(last_price=self.last)
    def history(self, period="5d"):
        closes = self.closes or []
        class Series(list):
            def dropna(s): return Series([c for c in s if c == c])
            @property
            def empty(s): return len(s) == 0
            @property
            def iloc(s): return s
        class Hist:
            empty = not closes
            def __getitem__(h, k): return Series(closes)
        return Hist()


class YahooHelpers(unittest.TestCase):
    def with_yf(self, tickers):
        mod = types.ModuleType("yfinance"); mod.Ticker = lambda name: tickers[name]
        return mock.patch.dict(sys.modules, {"yfinance": mod})

    def test_last_price_from_fast_info(self):
        with self.with_yf({"^VIX": FakeTicker(last=17.25)}):
            self.assertEqual(F._yf_last_price("^VIX"), 17.25)

    def test_falls_back_to_history_when_fast_info_fails(self):
        with self.with_yf({"^VIX": FakeTicker(boom=True, closes=[16.0, 17.5])}):
            self.assertEqual(F._yf_last_price("^VIX"), 17.5)

    def test_none_when_nothing_answers(self):
        with self.with_yf({"^VIX": FakeTicker(last=None, closes=[])}):
            self.assertIsNone(F._yf_last_price("^VIX"))

    def test_one_failing_ticker_leaves_only_its_own_cell_empty(self):
        def fake(ticker):
            if ticker == "^VIX":
                raise RuntimeError("rate limited")
            return 100.12345
        with mock.patch.object(F, "_yf_last_price", side_effect=fake):
            r = F.fetch_correlated_assets()
        self.assertEqual(r["vix"], "")
        self.assertEqual(r["dxy"], 100.1235)
        self.assertEqual(set(r), set(F._CORR_TICKERS.values()))

    def test_rates_use_the_same_pattern(self):
        with mock.patch.object(F, "_yf_last_price", return_value=4.2):
            r = F.fetch_rates()
        self.assertEqual(r, {"ust_3m": 4.2, "ust_10y": 4.2, "ust_30y": 4.2})


if __name__ == "__main__":
    unittest.main()
