"""Offline price fixtures. No requests to messaging services or live price feeds."""
import json
import unittest
from datetime import date, datetime
from unittest.mock import patch
from xml.etree import ElementTree

import fuel
import main
import steps

DAY = date(2027, 1, 2)
STAMP = "2027-01-02T07:00:00+00:00"
KEY = "ОККО|dp"


def quote(amount=80.0, stamp="2027-01-01", source="ria"):
    raw = {"ria": "ДП", "okko": "DP", "bigenergy": "ДП Євро"}[source]
    return dict(network="ОККО", fuel_key="dp", price=amount, source=source,
                source_url=fuel.URLS[source], source_date=stamp, scope="national",
                raw_product_name=raw, raw_evidence=f"{raw} {amount:.2f}", fetched_at=STAMP)


class FuelTest(unittest.TestCase):
    def test_recency_and_priority(self):
        cache = {KEY: quote()}
        newer = quote(81, "2027-01-02")
        older = quote(77, "2026-12-31", "okko")
        unknown = quote(82, None, "okko")
        self.assertEqual(fuel.reconcile([older, unknown], cache, DAY)[0], cache)
        self.assertEqual(fuel.reconcile([older, newer], cache, DAY)[0][KEY], newer)
        official = quote(82, "2027-01-02", "okko")
        for quotes in ([official, newer], [newer, official]):
            self.assertEqual(fuel.reconcile(quotes, cache, DAY)[0][KEY], official)
        with patch("fuel.collect", return_value=([], [newer])):
            fuel.prices(datetime(2027,1,2), {}, True, cache)
        self.assertEqual(cache[KEY], newer)
        self.assertEqual(fuel.reconcile([unknown], {}, DAY)[0][KEY]["source_date"], None)

    def test_sku(self):
        for source in fuel.SKU:
            for raw in ("Pulls Diesel", "ДП Mustang+", "ДП Euro+", "95 Nano", "AdBlue", "ДП+"):
                self.assertIsNone(fuel.sku(source, raw))
            for raw in ("95+", "А-95+", "95 Mustang", "Pulls 95"):
                self.assertNotEqual(fuel.sku(source, raw), "a95")
        products = [("95","pulls","Pulls 95"),("95","euro","A-95"),("ДП","euro","DP"),
                    ("ГАЗ","","SPBT"),("ДП","pulls","DP"),("100","pulls","Pulls 100")]
        body = json.dumps([dict(title=t, type=k, fuel_code=c, price=f"{70+i}.90")
                           for i,(t,k,c) in enumerate(products)])
        rows = list(fuel.parse("okko", body, fuel.URLS["okko"], STAMP))
        self.assertEqual([q["fuel_key"] for q in rows], list(fuel.FUELS))
        self.assertEqual([q["price"] for q in rows], [70.9,71.9,72.9,73.9])
        self.assertTrue(all(q["source_date"] is None and q["raw_evidence"] in body for q in rows))

    def test_validation(self):
        for bad in (0, -5, float("nan"), float("inf"), "bad", 151):
            self.assertFalse(fuel.valid(dict(quote(), price=bad), DAY))
        for kw in (dict(scope="region:Київ"), dict(source_date="2027-01-03"),
                   dict(raw_evidence="ДП 71,45"), dict(source_url="https://example.org")):
            self.assertFalse(fuel.valid(dict(quote(), **kw), DAY))

    def test_jump_and_independent_confirmation(self):
        old = {KEY: quote()}
        high = quote(100, "2027-01-02", "okko")
        copy = quote(100, "2027-01-02", "bigenergy")
        with self.assertLogs(level="WARNING") as logs:
            self.assertEqual(fuel.reconcile([high, copy], old, DAY)[0], old)
        self.assertIn("[FUEL_ANOMALY]", str(logs.output))
        self.assertEqual(fuel.reconcile([high, quote(100, "2027-01-02")], old, DAY)[0][KEY], high)
        self.assertEqual(fuel.reconcile([quote(96, "2027-01-02")], old, DAY)[0][KEY]["price"], 96)

    def test_http_403(self):
        cache = steps.read("fuel_cache.json")
        before = json.loads(json.dumps(cache))
        with patch("fuel.request", return_value=(403, "text/html", 0, "", STAMP)):
            result = fuel.prices(datetime(2028,1,1), {}, True, cache)
        self.assertTrue(result)
        self.assertEqual(result, before)
        self.assertEqual(cache, before)

    def test_table_and_plain(self):
        for amount, length in ((80.90,28),(100.99,32)):
            rows = {b+"|"+f:quote(amount) for b in fuel.NETWORKS for f in fuel.FUELS}
            del rows["БРСМ-Нафта|a95p"]
            text = fuel.block(rows, DAY)
            root = ElementTree.fromstring("<root>"+text+"</root>")
            pre = root.find("pre")
            self.assertEqual(len(pre),0)
            lines = pre.text.splitlines()
            self.assertEqual(len(lines),4)
            self.assertEqual({len(line) for line in lines},{length})
            self.assertRegex(pre.text, r"\A[А-Яа-яA-Z0-9+. —\n]+\Z")
            self.assertEqual(lines[-1][5:5+len(f"{amount:.2f}")], "—".center(len(f"{amount:.2f}")))
            plain = main.strip_html_for_viber(text)
            self.assertIn(pre.text, plain)
            self.assertNotIn("<", plain)

    def test_dates(self):
        rows = {b+"|dp":quote(stamp="2027-01-02") for b in fuel.NETWORKS}
        self.assertEqual(fuel.footer(rows,DAY), "Актуально на 02.01")
        self.assertEqual(fuel.footer(rows,date(2027,1,8)), "Дані АЗС від 02.01")
        rows["WOG|dp"]["source_date"] = "2026-12-30"
        self.assertEqual(fuel.footer(rows, DAY), "Оновлено: ОККО 02.01 · WOG 30.12 · БРСМ 02.01")
        rows["WOG|dp"]["source_date"] = None
        self.assertIn("WOG н/д",fuel.footer(rows,DAY))

    def test_ria_heading_and_region(self):
        body = """Сьогодні 02.01.2027 Інформація оновлена 2027-01-01
        <table class="refuel azs"><tr><th>ДП</th><th>А-95</th></tr>
        <tr><td>WOG</td><td>90.90</td><td>77.90</td></tr></table>
        <table class="city"><tr><td>WOG</td><td>70.01</td></tr></table>"""
        rows = list(fuel.parse("ria",body,fuel.URLS["ria"],STAMP))
        self.assertEqual([(q["fuel_key"], q["price"]) for q in rows],[("dp",90.9),("a95",77.9)])
        self.assertEqual(rows[0]["source_date"], "2027-01-01")

    def test_enkorr_date_and_deltas(self):
        html = """<table><tr><td>Мережа</td><td>ДП</td><td>LPG</td></tr>
        <tr><td>30.12.26</td><td>Зм.</td><td>30.12.26</td><td>Зм.</td></tr>
        <tr><td>ОККО</td><td>90,90</td><td>-1</td><td>56,90</td><td>0</td></tr>
        <tr><td>Середня ціна в Україні</td></tr></table>"""
        rows = list(fuel.parse("enkorr",html, fuel.URLS["enkorr"]+"/article/123", STAMP))
        self.assertEqual([q["price"] for q in rows], [90.9,56.9])
        self.assertEqual(rows[1]["source_date"],"2026-12-30")
