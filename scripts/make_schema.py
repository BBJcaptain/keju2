#!/usr/bin/env python3
"""Writes data/schema.json and docs/DATA-DICTIONARY.md from the column table below and the annual CSV.

The column table is the single place where a column is described. tests/test_schema.py fails when the CSV header and this table
disagree, so a new column cannot be added to the collector without a description and a bump of SCHEMA_VERSION.
first_value_utc is read from the data (the first row in which the column is not empty), it is not written by hand.
Standard library only.   python3 scripts/make_schema.py [data/2026.csv]
"""
import csv, json, os, sys

SCHEMA_VERSION = "1.0"

# name, type, unit, description. Source named in each description. "derived" means computed in the collector from other columns.
COLUMNS = [
    ("timestamp", "datetime", "UTC", "ISO 8601 time the collector finished its run, with microseconds and +00:00."),
    ("uob_100g_buy", "float", "SGD", "UOB 100 g Argor bar, Bank Buys (UOB pays you). Source: UOB gold-silver JSON, item ACB."),
    ("uob_100g_sell", "float", "SGD", "UOB 100 g Argor bar, Bank Sells (you pay UOB). UOB."),
    ("uob_1kg_buy", "float", "SGD", "UOB 1 kg cast bar (CTB), Bank Buys. UOB."),
    ("uob_1kg_sell", "float", "SGD", "UOB 1 kg cast bar, Bank Sells. UOB."),
    ("gold_spot_usd_avg", "float", "USD per troy oz", "Spot gold: mean of the sources that answered (CNBC, GoldPrice.org, fallback Yahoo GC=F). One source when only one answered, see gold_cross_validated."),
    ("gold_spot_cnbc", "float", "USD per troy oz", "Spot gold from CNBC. Text 'No Data' when the source failed."),
    ("gold_spot_goldprice_org", "float", "USD per troy oz", "Spot gold from GoldPrice.org, or from Yahoo GC=F futures when GoldPrice.org failed. The column name stays the same in both cases."),
    ("gold_cross_validated", "bool", "", "True when at least two spot sources answered. It does not test that they agree."),
    ("usdsgd_avg", "float", "SGD per USD", "USD/SGD: mean of ExchangeRate-API and Frankfurter."),
    ("usdsgd_exchangerate_api", "float", "SGD per USD", "USD/SGD from open.er-api.com."),
    ("usdsgd_frankfurter", "float", "SGD per USD", "USD/SGD from api.frankfurter.dev (ECB reference rate)."),
    ("forex_cross_validated", "bool", "", "True when both USD/SGD sources answered."),
    ("spot_sgd_per_gram", "float", "SGD per gram", "Derived: gold_spot_usd_avg times usdsgd_avg divided by 31.1035."),
    ("spot_sgd_per_kg", "float", "SGD per kg", "Derived: spot_sgd_per_gram times 1000."),
    ("uob_1kg_premium_sgd", "float", "SGD", "Derived: uob_1kg_buy minus spot_sgd_per_kg. Positive means UOB's buy price is above spot."),
    ("uob_1kg_premium_pct", "float", "percent", "Derived: uob_1kg_premium_sgd divided by spot_sgd_per_kg times 100."),
    ("uob_spread_sgd", "float", "SGD", "Derived: uob_1kg_buy minus uob_1kg_sell. Negative: the Bank Sells price is the higher one."),
    ("uob_spread_pct", "float", "percent", "Derived: uob_spread_sgd divided by uob_1kg_buy times 100. Negative for the same reason. Not the same sign convention as the GSA spread."),
    ("spot_stale", "bool", "", "True when spot was unchanged (within 0.01 USD) over the last two rows, typical outside market hours."),
    ("uob_gsa_sell", "float", "SGD per gram", "UOB Gold Savings Account, Bank Sells. UOB."),
    ("uob_gsa_buy", "float", "SGD per gram", "UOB Gold Savings Account, Bank Buys. UOB."),
    ("uob_gsa_spread_pct", "float", "percent", "Derived: (uob_gsa_sell minus uob_gsa_buy) divided by uob_gsa_sell times 100. Positive."),
    ("spot_24h_open", "float", "USD per troy oz", "Derived from this file's own rows: first spot value in the last 24 hours."),
    ("spot_24h_high", "float", "USD per troy oz", "Derived: highest spot in the last 24 hours."),
    ("spot_24h_low", "float", "USD per troy oz", "Derived: lowest spot in the last 24 hours."),
    ("spot_24h_range", "float", "USD per troy oz", "Derived: high minus low."),
    ("uob_1kg_24h_open", "float", "SGD", "Derived: first uob_1kg_sell in the last 24 hours."),
    ("uob_1kg_24h_high", "float", "SGD", "Derived: highest uob_1kg_sell in the last 24 hours."),
    ("uob_1kg_24h_low", "float", "SGD", "Derived: lowest uob_1kg_sell in the last 24 hours."),
    ("uob_1kg_24h_range", "float", "SGD", "Derived: high minus low."),
    ("uob_gsa_24h_open", "float", "SGD per gram", "Derived: first uob_gsa_sell in the last 24 hours."),
    ("uob_gsa_24h_high", "float", "SGD per gram", "Derived: highest uob_gsa_sell in the last 24 hours."),
    ("uob_gsa_24h_low", "float", "SGD per gram", "Derived: lowest uob_gsa_sell in the last 24 hours."),
    ("uob_gsa_24h_range", "float", "SGD per gram", "Derived: high minus low."),
    ("spot_bb_upper", "float", "USD per troy oz", "Derived: Bollinger upper band, 20 daily closes, 2 standard deviations (Keju setting)."),
    ("spot_bb_mid", "float", "USD per troy oz", "Derived: Bollinger middle band, the 20 day simple average."),
    ("spot_bb_lower", "float", "USD per troy oz", "Derived: Bollinger lower band."),
    ("spot_bb_width_pct", "float", "percent", "Derived: band width as a percent of the middle band."),
    ("spot_sma_20", "float", "USD per troy oz", "Derived: 20 day simple average of daily closes. One close per UTC trading day, Monday to Friday."),
    ("spot_sma_50", "float", "USD per troy oz", "Derived: 50 day simple average."),
    ("spot_sma_200", "float", "USD per troy oz", "Derived: 200 day simple average."),
    ("spot_ema_12", "float", "USD per troy oz", "Derived: 12 day exponential average."),
    ("spot_ema_20", "float", "USD per troy oz", "Derived: 20 day exponential average."),
    ("spot_ema_26", "float", "USD per troy oz", "Derived: 26 day exponential average."),
    ("spot_ema_50", "float", "USD per troy oz", "Derived: 50 day exponential average."),
    ("spot_ema_100", "float", "USD per troy oz", "Derived: 100 day exponential average."),
    ("spot_ema_osc", "float", "USD per troy oz", "Derived: spot_ema_12 minus spot_ema_26."),
    ("spot_roc_24h", "float", "percent", "Derived: change of spot against the value 24 hours earlier."),
    ("spot_roc_7d", "float", "percent", "Derived: change of spot against the value 7 days earlier."),
    ("spot_roc_21", "float", "percent", "Derived: rate of change over 21 trading days (about one trading month)."),
    ("spot_roc_63", "float", "percent", "Derived: rate of change over 63 trading days (about three trading months)."),
    ("timid_c1_price_gt_ema100", "int 0/1", "", "Keju's stand in for Weldon's TIMID input 1: spot above EMA100. The book does not publish the exact TIMID formula (Weldon, Gold Trading Boot Camp, 2007, pp. 255 to 257)."),
    ("timid_c2_ema50_gt_ema100", "int 0/1", "", "TIMID input 2: EMA50 above EMA100."),
    ("timid_c3_ema20_gt_sma20", "int 0/1", "", "TIMID input 3: EMA20 above SMA20."),
    ("timid_c4_roc21_positive", "int 0/1", "", "TIMID input 4: 21 day rate of change above zero."),
    ("timid_c5_roc21_gt_roc63", "int 0/1", "", "TIMID input 5: 21 day rate of change above the 63 day one."),
    ("timid_score", "int 0 to 5", "", "Derived: sum of the five inputs."),
    ("timid_zone", "string", "", "Derived: label for the score."),
    ("xau_eur", "float", "EUR per troy oz", "Derived: spot times the ExchangeRate-API rate for EUR."),
    ("xau_gbp", "float", "GBP per troy oz", "Derived, as xau_eur, for GBP."),
    ("xau_jpy", "float", "JPY per troy oz", "Derived, as xau_eur, for JPY."),
    ("xau_aud", "float", "AUD per troy oz", "Derived, as xau_eur, for AUD."),
    ("xau_cad", "float", "CAD per troy oz", "Derived, as xau_eur, for CAD."),
    ("xau_chf", "float", "CHF per troy oz", "Derived, as xau_eur, for CHF."),
    ("xau_cny", "float", "CNY per troy oz", "Derived, as xau_eur, for CNY."),
    ("xau_inr", "float", "INR per troy oz", "Derived, as xau_eur, for INR."),
    ("xau_hkd", "float", "HKD per troy oz", "Derived, as xau_eur, for HKD."),
    ("xau_sgd", "float", "SGD per troy oz", "Derived, as xau_eur, for SGD."),
    ("xag_usd", "float", "USD per troy oz", "COMEX silver futures SI=F, last price from Yahoo Finance (yfinance)."),
    ("vix", "float", "index points", "CBOE VIX, ^VIX, last price from Yahoo Finance. Not collected before its first value, see data/quality.json."),
    ("dxy", "float", "index points", "US Dollar Index DX-Y.NYB, Yahoo Finance. Not collected before its first value, see data/quality.json."),
    ("spx", "float", "index points", "S&P 500 ^GSPC, Yahoo Finance. Not collected before its first value."),
    ("wti_oil", "float", "USD per barrel", "WTI crude futures CL=F, Yahoo Finance. Not collected before its first value."),
    ("btc_usd", "float", "USD", "Bitcoin BTC-USD, Yahoo Finance. Not collected before its first value."),
    ("xpt_usd", "float", "USD per troy oz", "COMEX platinum futures PL=F, Yahoo Finance. Not collected before its first value."),
    ("ust_3m", "float", "percent", "US 13 week T-bill yield ^IRX, Yahoo Finance."),
    ("ust_10y", "float", "percent", "US 10 year Treasury yield ^TNX, Yahoo Finance."),
    ("ust_30y", "float", "percent", "US 30 year Treasury yield ^TYX, Yahoo Finance."),
    ("cot_date", "date", "", "Report date of the CFTC Commitments of Traders row below (weekly, cached between releases)."),
    ("cot_noncomm_long", "int", "contracts", "CFTC non commercial long positions, COMEX Gold 100 Troy Oz (market code 088691)."),
    ("cot_noncomm_short", "int", "contracts", "CFTC non commercial short positions."),
    ("cot_noncomm_net", "int", "contracts", "Derived: long minus short, non commercial."),
    ("cot_comm_long", "int", "contracts", "CFTC commercial long positions."),
    ("cot_comm_short", "int", "contracts", "CFTC commercial short positions."),
    ("cot_comm_net", "int", "contracts", "Derived: long minus short, commercial."),
]


def first_values(csv_path):
    first = {}
    if not os.path.exists(csv_path):
        return first
    with open(csv_path, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k, v in r.items():
                if k not in first and v not in ("", None, "No Data"):
                    first[k] = (r.get("timestamp") or "")[:19] + "Z"
    return first


def build(csv_path):
    fv = first_values(csv_path)
    cols = [dict(name=n, type=t, unit=u, description=d, first_value_utc=fv.get(n)) for n, t, u, d in COLUMNS]
    return dict(schema_version=SCHEMA_VERSION, file="data/<YYYY>.csv, data/<YYYY-MM>.csv", columns=cols,
                notes=["Text 'No Data' replaces a number when a source failed in that run.",
                       "A column added later is empty in older rows. first_value_utc says when each column starts.",
                       "data/compact-<YYYY>.csv holds only the columns the dashboard reads, with the same rows."])


def markdown(doc):
    out = ["# Data dictionary", "",
           f"Schema version {doc['schema_version']}. Generated by `scripts/make_schema.py` from the table in that file and from `data/2026.csv`. "
           "Do not edit by hand. The collector writes these columns, in this order, to `data/<YYYY>.csv` and `data/<YYYY-MM>.csv`.", "",
           "A source that failed in a run leaves the text `No Data` in its columns. A column that was added later is empty in older rows, "
           "`first value` says since when it has data. `data/quality.json` lists the gaps after that.", "",
           "| # | Column | Type | Unit | First value (UTC) | Description |", "|---|---|---|---|---|---|"]
    for i, c in enumerate(doc["columns"], 1):
        out.append(f"| {i} | `{c['name']}` | {c['type']} | {c['unit']} | {c['first_value_utc'] or ''} | {c['description']} |")
    out += ["", "## Rules for changing the schema", "",
            "1. A new column goes at the end of the row, never in the middle. Older files get it by the collector's header migration.",
            "2. Add it to `COLUMNS` in `scripts/make_schema.py`, raise `SCHEMA_VERSION` (minor for a new column, major for a renamed, removed or re-defined one), run the script, commit the three outputs.",
            "3. `tests/test_schema.py` fails until the header and the table agree.", ""]
    return "\n".join(out)


def main(argv=None):
    argv = argv or sys.argv[1:]
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    doc = build(argv[0] if argv else os.path.join(root, "data", "2026.csv"))
    with open(os.path.join(root, "data", "schema.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    with open(os.path.join(root, "docs", "DATA-DICTIONARY.md"), "w", encoding="utf-8") as f:
        f.write(markdown(doc))
    print(f"{len(doc['columns'])} columns, schema {doc['schema_version']}")


if __name__ == "__main__":
    main()
