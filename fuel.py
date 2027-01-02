"""National pump prices. Dates belong to publications, never to HTTP requests."""
import argparse
import json
import logging
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
TMP = ROOT / "tmp_preview"
NETWORKS = ("ОККО", "WOG", "БРСМ-Нафта")
LABELS = ("ОККО", "WOG", "БРСМ")
FUELS = ("a95p", "a95", "dp", "gas")
OFFICIAL = {"okko": NETWORKS[0], "wog": NETWORKS[1], "brsm": NETWORKS[2]}
URLS = {
    "okko": "https://www.okko.ua/api/uk/fuels",
    "wog": "https://wog.ua/ua/fuels/",
    "brsm": "https://brsm-nafta.com/",
    "ria": "https://auto.ria.com/uk/toplivo/",
    "bigenergy": "https://bigenergy.com.ua/tsiny-na-palne/",
    "enkorr": "https://enkorr.ua/uk/news",
}
ARTICLE = re.compile(r"https://enkorr\.ua/uk/news/[\w-]+/\d+")
SKU = {
    "okko": {"Pulls 95": "a95p", "A-95": "a95", "DP": "dp", "SPBT": "gas"},
    "wog": {"95 Mustang Євро5-Е10": "a95p", "95 Євро5-Е10": "a95",
            "ДП Євро5": "dp", "ГАЗ": "gas"},
    "brsm": {"А-95": "a95", "ДП": "dp", "Газ": "gas"},
    "ria": {"А-95+": "a95p", "А-95": "a95", "ДП": "dp", "Газ": "gas"},
    "bigenergy": {"95 Mustang": "a95p", "Pulls 95": "a95p", "95 Євро5-Е10": "a95",
                  "А-95 Євро": "a95", "ДП Євро5": "dp", "ДП Євро": "dp",
                  "ГАЗ": "gas", "Газ": "gas"},
    "enkorr": {"А-95+": "a95p", "А-95": "a95", "ДП": "dp", "LPG": "gas"},
}
DENY = {"dp": r"pulls|mustang|nano|преміум|premium|\+",
        "a95": r"pulls|mustang|nano|преміум|premium|\+"}
NUMBER = re.compile(r"(?<![\d.,+\-])\d{2,3}[,.]\d{2}(?!\d)")


def sku(source, raw):
    key = SKU[source].get(raw)
    if key in DENY and re.search(DENY[key], raw, re.I):
        return None
    return key


def visible(node):
    return " ".join(" ".join(node.stripped_strings).split())


def okko(body):
    expected = {"Pulls 95": ("95", "pulls"), "A-95": ("95", "euro"),
                "DP": ("ДП", "euro"), "SPBT": ("ГАЗ", "")}
    for match in re.finditer(r'\{[^{}]{0,500}"fuel_code"[^{}]{0,500}\}', body):
        item = json.loads(match.group())
        raw = item["fuel_code"]
        if expected.get(raw) == (item.get("title"), item.get("type")):
            yield "ОККО", raw, item["price"], None, match.group()


def wog(soup):
    if "середньої ціни по Україні" not in visible(soup):
        return
    for node in soup.select('[class*="fuel_item"]'):
        line = visible(node)
        raw, _, token = line.rpartition(" ")
        yield "WOG", raw, token, None, line


def brsm(soup):
    # A station selector or a regional offer is not a national dataset.
    for table in soup.select("table"):
        if "середня ціна по україні" not in visible(table).lower():
            continue
        for tr in table.select("tr"):
            cells = [visible(c) for c in tr.select("td")]
            if len(cells) == 2:
                yield NETWORKS[2], *cells, None, visible(tr)


def ria(soup):
    # The page title contains today's date even when the prices are older.
    stamp = re.search(r"Інформація оновлена (\d{4}-\d\d-\d\d)", visible(soup))
    table = soup.select_one("table.refuel.azs")
    if not table or not stamp:
        return
    header = [visible(c) for c in table.select("tr")[0].select("th")]
    if len(set(header)) != len(header) or "А-95" not in header:
        return
    for tr in table.select("tr")[1:]:
        cells = [visible(c) for c in tr.select("td")]
        if len(cells) == len(header) + 1 and cells[0] in NETWORKS:
            for raw, token in zip(header, cells[1:]):
                yield cells[0], raw, token, stamp[1], visible(tr)


def bigenergy(soup):
    for table in soup.select("table"):
        for tr in table.select("tr"):
            label = tr.find("th")
            if not label:
                continue
            name = visible(label).split()[0]
            if name not in ("WOG", "OKKO"):
                continue
            for td in tr.select("td"):
                token, _, raw = visible(td).partition(" ")
                # "отримано" describes the aggregator's fetch, not a price update.
                yield ("ОККО" if name == "OKKO" else name), raw, token, None, visible(td)


def enkorr(soup):
    for table in soup.select("table"):
        rows = table.select("tr")
        if len(rows) < 3 or "Середня ціна в Україні" not in visible(table):
            continue
        labels = [visible(c) for c in rows[0].select("th,td")][1:]
        dates = [visible(c) for c in rows[1].select("th,td")]
        if len(dates) != len(labels)*2 or any(not v.startswith("Зм") for v in dates[1::2]):
            continue
        for tr in rows[2:]:
            cells = [visible(c) for c in tr.select("td")]
            if len(cells) != len(dates)+1:
                continue
            brand = {"OKKO": "ОККО", "БРСМ": NETWORKS[2]}.get(cells[0], cells[0])
            if brand in NETWORKS:
                for label, token, stamp in zip(labels, cells[1::2], dates[::2]):
                    fmt = "%d.%m.%y" if len(stamp) == 8 else "%d.%m.%Y"
                    yield brand, label, token, datetime.strptime(stamp, fmt).date().isoformat(), visible(tr)


PARSERS = {"okko": okko, "wog": wog, "brsm": brsm, "ria": ria,
           "bigenergy": bigenergy, "enkorr": enkorr}


def parse(source, body, url, fetched):
    document = body if source == "okko" else BeautifulSoup(body, "html.parser")
    for brand, raw, token, stamp, evidence in PARSERS[source](document):
        key = sku(source, raw)
        if not key or token in ("-", "—", ""):
            continue
        if not NUMBER.fullmatch(str(token)):
            logging.warning("[FUEL_ANOMALY] %s %s %s invalid amount", source, brand, raw)
            continue
        yield dict(network=brand, fuel_key=key, price=round(float(token.replace(",", ".")), 2),
                   raw_product_name=raw, source=source, source_url=url, source_date=stamp,
                   fetched_at=fetched, scope="national", raw_evidence=evidence)


def request(url):
    response = requests.get(url, timeout=(3, 7), allow_redirects=False)
    return (response.status_code, response.headers.get("Content-Type", ""), len(response.content),
            response.content.decode("utf8", "replace"), datetime.now(timezone.utc).isoformat())


def scan(source):
    reports, quotes = [], []

    def load(url, index=False):
        report = dict(source=source, url=url, status="error", count=0)
        reports.append(report)
        try:
            status, mime, size, body, fetched = request(url)
            report.update(status=status, mime=mime, size=size)
            if status != 200:
                return
            if index:
                return BeautifulSoup(body, "html.parser")
            found = list(parse(source, body, url, fetched))
            report["count"] = len(found)
            quotes.extend(found)
        except (requests.RequestException, RuntimeError, ValueError, KeyError, IndexError, TypeError) as exc:
            report["error"] = type(exc).__name__

    url = URLS[source]
    if source != "enkorr":
        load(url)
    else:
        listing = load(url, index=True)
        if listing:
            links = {}
            for link in listing.select("a[href]"):
                article = urljoin(url, link["href"])
                if ARTICLE.fullmatch(article) and re.search(r"мереж|на АЗС|роздріб|АЗС .*цін", visible(link), re.I):
                    links[article] = None
            for article in list(links)[:4]:
                load(article)
    return reports, quotes


def collect():
    reports, quotes = [], []
    with ThreadPoolExecutor(max_workers=len(URLS)) as pool:
        for details, items in pool.map(scan, URLS):
            reports.extend(details)
            quotes.extend(items)
    return reports, quotes


def valid(q, today):
    try:
        price, source, url = q["price"], q["source"], q["source_url"]
        if source == "enkorr":
            if not ARTICLE.fullmatch(url):
                return False
        elif url != URLS[source]:
            return False
        if source in OFFICIAL and OFFICIAL[source] != q["network"]:
            return False
        stamp = q["source_date"]
        return (q["network"] in NETWORKS and q["scope"] == "national"
                and q["fuel_key"] in FUELS and sku(source, q["raw_product_name"]) == q["fuel_key"]
                and (stamp is None or date.fromisoformat(stamp) <= today)
                and datetime.fromisoformat(q["fetched_at"]).utcoffset() == timezone.utc.utcoffset(None)
                and isinstance(price, (float, int)) and math.isfinite(price) and 20 <= price <= 150
                and price in [float(x.replace(",", ".")) for x in NUMBER.findall(q["raw_evidence"])])
    except (KeyError, ValueError, TypeError, OverflowError):
        return False


def independent(q):
    # BigEnergy republishes the official feeds, so it cannot confirm their jumps.
    return q["network"] if q["source"] in (*OFFICIAL, "bigenergy") else q["source"]


def reconcile(quotes, cache, today):
    buckets = defaultdict(list)
    decisions = []
    for cached, items in ((True, cache.items()), (False, ((None, q) for q in quotes))):
        for stored_key, q in items:
            if not valid(q, today):
                logging.warning("[FUEL_ANOMALY] invalid %s %s", q.get("source"), q.get("network"))
                decisions.append((q, cached, "invalid"))
                continue
            key = q["network"] + "|" + q["fuel_key"]
            if not cached or key == stored_key:
                buckets[key].append((q, cached))

    def rank(item):
        q, cached = item
        tier = 0 if cached else 2 if q["source"] in OFFICIAL else 1
        return (q["source_date"] or "", tier, q["source"] == "ria", q["source_url"])

    chosen = {}
    for key, items in sorted(buckets.items()):
        old = next((q for q, cached in items if cached), None)
        for q, cached in sorted(items, key=rank, reverse=True):
            if key in chosen:
                reason = "older/lower priority"
            elif (old and abs(q["price"] - old["price"]) > old["price"] * .20 + 1e-9
                  and not any(not prior and independent(other) != independent(q)
                              and other["price"] == q["price"]
                              and (other["source_date"] or "") >= (q["source_date"] or "")
                              for other, prior in items)):
                reason = "unconfirmed jump >20%"
                logging.warning("[FUEL_ANOMALY] %s %s %s", key, q["source"], reason)
            else:
                chosen[key] = q
                reason = "selected"
            decisions.append((q, cached, reason))
    return chosen, decisions


def prices(now, last, dry, cache, probe=False):
    try:
        reports, quotes = collect()
    except Exception as exc:
        logging.warning("Fuel collection failed: %s", type(exc).__name__)
        reports, quotes = [], []
    rows, decisions = reconcile(quotes, cache, now.date())
    cache.update(rows)
    status = {r["url"]: r["status"] for r in reports}
    for report in reports:
        print("FUEL", report["source"], report["status"], "quotes", report["count"],
              report.get("error", ""), report["url"] if probe else "",
              (report.get("mime", ""), report.get("size", 0)) if probe else "")
    if probe:
        print("network | source | http_status | source_date | scope | raw_sku -> fuel_key | price | decision/reason")
    for q, cached, reason in decisions:
        source = ("cache/" if cached else "") + q.get("source", "?")
        if probe:
            print(q.get("network"), source, "-" if cached else status.get(q.get("source_url"), "-"),
                  q.get("source_date") or "н/д", q.get("scope"),
                  f"{q.get('raw_product_name')} -> {q.get('fuel_key')}", q.get("price"), reason, sep=" | ")
    if not probe:
        for brand in NETWORKS:
            selected = {f"{'cache/' if cached else ''}{q['source']} {q['source_date'] or 'н/д'}"
                        for q, cached, reason in decisions if reason == "selected" and q["network"] == brand}
            print(brand, ", ".join(sorted(selected)) or "missing")
    return rows


def footer(rows, day):
    dates = []
    for brand in NETWORKS:
        values = {rows[brand+"|"+f]["source_date"] for f in FUELS if brand+"|"+f in rows}
        # If products differ in age, show the oldest confirmed date conservatively.
        dates.append(min(values) if values and None not in values else None)
    if len(set(dates)) == 1 and dates[0]:
        stamp = date.fromisoformat(dates[0])
        return ("Актуально на " if stamp == day else "Дані АЗС від ") + stamp.strftime("%d.%m")
    return "Оновлено: " + " · ".join(
        label + " " + (date.fromisoformat(d).strftime("%d.%m") if d else "н/д")
        for label, d in zip(LABELS, dates))


def block(rows, day=None):
    if not rows:
        return ""
    data = []
    for brand in NETWORKS:
        data.append([f"{rows[brand+'|'+f]['price']:.2f}" if brand+"|"+f in rows else "—"
                     for f in FUELS])
    widths = [max(5, *map(len, column)) for column in zip(*data)]
    header = ["95+", "95", "ДП", "Газ"]
    lines = []
    for label, cells in zip(("АЗС", *LABELS), (header, *data)):
        values = [v.center(w) if cells is header or v == "—" else v.rjust(w)
                  for v, w in zip(cells, widths)]
        lines.append(f"{label:<4} " + " ".join(values))
    return "<b>⛽ Пальне (грн/л)</b>\n<pre>" + "\n".join(lines) + "</pre>\n<i>" + footer(rows, day) + "</i>"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", required=True, action="store_true")
    parser.parse_args()
    local_cache = json.loads((ROOT / "state/fuel_cache.json").read_text("utf8"))
    now = datetime.now(ZoneInfo("Europe/Kyiv"))
    print(block(prices(now, {}, True, local_cache, probe=True), now.date()))
