"""Fuel quotes with dated fallback. Evidence is extracted visible page text."""
from datetime import datetime
from pathlib import Path
import json
import logging
import os
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

import transport

ROOT = Path(__file__).resolve().parent
TMP = ROOT / "tmp"
NETWORKS = ("ОККО", "WOG", "БРСМ-Нафта")
FUELS = ("А-95+", "А-95", "ДП", "Газ")
OFFICIAL = ("https://www.okko.ua/fuels", "https://wog.ua/ua/fuels/", "https://brsm-nafta.com/")
NEWS = "https://enkorr.ua/uk/news"
OKKO_API = "https://www.okko.ua/api/uk/fuels"
ALLOWED = {urlsplit(u).netloc for u in (*OFFICIAL, NEWS)}
NUMBER = re.compile(r'(?<![\d.,+\-])\d{2,3}[,.]\d{2}(?!\d)')


def allowed(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc in ALLOWED and not parts.query and not parts.fragment


def download(url):
    if not allowed(url):
        raise ValueError("Source not allowed")
    try:
        response = transport.get(url, timeout=(3, 6), attempts=1, allow_redirects=False)
        return BeautifulSoup(response.content.decode("utf8"), "html.parser")
    except (RuntimeError, UnicodeError) as exc:
        logging.warning("%s: %s", url, exc)
        return BeautifulSoup("", "html.parser")


def visible(node):
    return " ".join(node.stripped_strings)


def verified(quote, body, previous=None):
    evidence = quote["raw_evidence"]
    price = quote["price"]
    return (allowed(quote["source_url"]) and evidence in body and 20 <= price <= 150
            and price in [float(n.replace(",", ".")) for n in NUMBER.findall(evidence)]
            and (previous is None or abs(price - previous) <= 15))


def add(rows, last, brand, fuel, token, url, date, evidence, body):
    if not NUMBER.fullmatch(token):
        return
    key = brand + "|" + fuel
    quote = dict(price=float(token.replace(",", ".")), source_url=url,
                 updated_at=date, raw_evidence=evidence)
    old = last.get(key, {}).get("price")
    if verified(quote, body, old):
        rows.setdefault(key, quote)
    else:
        logging.warning("Rejected price or jump: %s", key)


def fuel_name(label):
    name = " ".join(label.upper().replace("A-", "А-").split())
    return {"95 PULLS": "А-95+", "PULLS 95": "А-95+", "А-95+": "А-95+",
            "95 ЄВРО": "А-95", "А-95": "А-95", "ДП ЄВРО": "ДП", "ДП": "ДП",
            "ГАЗ": "Газ", "LPG": "Газ"}.get(name)


def parse_okko(body, rows, last, stamp, endpoint=OKKO_API):
    # Preserve verbatim JSON, including the product name and its price in the same object.
    for match in re.finditer(r'\{[^{}]{0,500}"fuel_code"[^{}]{0,500}\}', body):
        evidence = match.group()
        try:
            item = json.loads(evidence)
        except ValueError:
            continue
        label = {("95", "pulls"): "95 PULLS", ("95", "euro"): "95 ЄВРО",
                 ("ДП", "euro"): "ДП ЄВРО", ("ГАЗ", ""): "ГАЗ"}.get(
                     (item.get("title"), item.get("type")))
        if label:
            add(rows, last, "ОККО", fuel_name(label), str(item.get("price")), endpoint,
                stamp, evidence, body)


def official(rows, last, now):
    stamp = now.isoformat(timespec="minutes")
    for brand, url in zip(NETWORKS, OFFICIAL):
        if brand == "ОККО":
            for endpoint in (OKKO_API, OFFICIAL[0]):
                try:
                    body = transport.get(endpoint, allow_redirects=False, timeout=(3, 6), attempts=2).content.decode("utf8")
                    parse_okko(body, rows, last, stamp, endpoint)
                except (RuntimeError, UnicodeError) as exc:
                    logging.warning("OKKO: %s", exc)
                if sum(k.startswith("ОККО|") for k in rows) == 4:
                    break
            print(brand, "official prices:", sum(k.startswith("ОККО|") for k in rows))
            continue
        soup = download(url)
        body = visible(soup)
        if brand == "WOG":
            for node in soup.select('[class*="fuel_item"]'):
                line = visible(node)
                name, _, price = line.rpartition(" ")
                fuel = {"ДП Євро5": "ДП", "95 Євро5-Е10": "А-95",
                        "95 Mustang Євро5-Е10": "А-95+", "ГАЗ": "Газ"}.get(name)
                if fuel:
                    add(rows, last, brand, fuel, price, url, now.isoformat(timespec="minutes"), line, body)
        else:
            for tr in soup.select("table tr"):
                cells = [visible(c) for c in tr.select("td")]
                if len(cells) == 2 and fuel_name(cells[0]):
                    add(rows, last, brand, fuel_name(cells[0]), cells[1], url, now.isoformat(timespec="minutes"),
                        visible(tr), body)
        print(brand, "official prices:", sum(k.startswith(brand+"|") for k in rows))


def parse_table(soup, url, now, rows, last):
    body = visible(soup)
    for table in soup.select("table"):
        lines = table.select("tr")
        if len(lines) < 3:
            continue
        headings = [visible(c) for c in lines[0].select("th,td")]
        if len(headings) < 2:
            headings = visible(lines[0]).split()
        columns = [fuel_name(h) for h in headings[1:]]
        if not columns or not any(columns):
            continue
        dates = re.findall(r"\b\d\d\.\d\d\.\d\d\b", visible(lines[1]))
        if len(dates) != len(columns) or len(set(dates)) != 1:
            continue
        try:
            date = datetime.strptime(dates[0], "%d.%m.%y").date()
        except ValueError:
            continue
        if not 0 <= (now.date() - date).days <= 1:
            continue
        for tr in lines[2:]:
            cols = [visible(c) for c in tr.select("td")]
            if len(cols) != 1 + 2 * len(columns):
                continue
            brand = {"OKKO": "ОККО", "БРСМ": "БРСМ-Нафта"}.get(cols[0], cols[0])
            if brand in NETWORKS:
                for fuel, token in zip(columns, cols[1::2]):
                    if fuel:
                        add(rows, last, brand, fuel, token, url, date.isoformat(), visible(tr), body)


def deepseek(endpoint, payload):
    key = os.environ["DEEPSEEK_API_KEY"]
    return transport.post("https://api.deepseek.com/v1/" + endpoint, json=payload,
                          headers={"Authorization": "Bearer " + key}, allow_redirects=False, attempts=1, timeout=(3, 10)).json()


def ask(prompt, data):
    result = deepseek("chat/completions", {
        "model": "deepseek-flash", "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]})
    return result["choices"][0]["message"]["content"].strip()


def search(now, rows, last):
    # Only allow a current, dated table with independently verifiable rows.
    result = deepseek("tools/search", {"query": "site:enkorr.ua роздрібні ціни ОККО БРСМ WOG"})
    for hit in result.get("results", [])[:5]:
        url = hit.get("url", "")
        if not allowed(url) or not re.fullmatch(r"https://enkorr.ua/(uk|ru)/news/[\w-]+/\d+", url):
            continue
        # Never admit a generated price. Require both the actual source and a model cross-check.
        candidates = {}
        parse_table(download(url), url, now, candidates, last)
        for key, q in candidates.items():
            if key not in rows and ask("Does this row contain the specified price? Answer YES or NO.", q) == "YES":
                rows[key] = q


def collect(now, last):
    rows = {}
    official(rows, last, now)
    visited = set()
    for index in [NEWS, NEWS+"/2", NEWS+"/3"]:
        if complete(rows):
            break
        news = download(index)
        for link in news.select("a[href]"):
            url = urljoin(index, link["href"])
            if (url in visited or not re.fullmatch(NEWS+r"/[\w-]+/\d+", url)
                    or not re.search(r"мереж|на АЗС|роздріб|АЗС .*цін", visible(link), re.I)):
                continue
            visited.add(url)
            parse_table(download(url), url, now, rows, last)
            if complete(rows) or len(visited) >= 8:
                break
        if complete(rows) or len(visited) >= 8:
            break
    if not os.getenv("DEEPSEEK_API_KEY"):
        logging.warning("DEEPSEEK_API_KEY missing, direct sources only")
    elif not complete(rows):
        try:
            search(now, rows, last)
        except (RuntimeError, KeyError, TypeError, ValueError, IndexError, AttributeError):
            logging.warning("DeepSeek search unavailable")
    return rows


def complete(rows):
    return all(f"{brand}|{fuel}" in rows for brand in NETWORKS for fuel in FUELS[1:])


def block(rows, last, arrows=True, day=None):
    if not rows:
        return ""
    lines = ["⛽ Пальне (грн/л)"]
    for brand, label in zip(NETWORKS, ("🟢 ОККО", "🟡 WOG", "🔵 БРСМ")):
        parts = []
        for product in FUELS:
            key = brand + "|" + product
            if key not in rows:
                continue
            price = rows[key]["price"]
            previous = last.get(key, {}).get("price")
            delta = ""
            if arrows and previous is not None and previous != price:
                delta = "▲" if price > previous else "▼"
            parts.append(f"{product.removeprefix('А-')} {price:.2f}{delta}")
        if parts:
            if day:
                stamps = [datetime.fromisoformat(v["updated_at"]).date()
                          for k, v in rows.items() if k.startswith(brand + "|")]
                if min(stamps) < day or any(v.get("cached") for k, v in rows.items() if k.startswith(brand + "|")):
                    label += f" ({min(stamps):%d.%m})"
            lines.append(label + ": " + " | ".join(parts))
    return "\n".join(lines)


def prices(now, last, dry, cache):
    try:
        fresh = collect(now, last)
    except Exception as exc:
        logging.warning("Fuel unavailable (%s)", type(exc).__name__)
        fresh = {}
    rows = {}
    for brand in NETWORKS:
        # Use a single date per network. Never label yesterday's prices as live.
        candidates = []
        for source, quotes in (("live", fresh), ("cache", cache)):
            for key, q in quotes.items():
                if not key.startswith(brand + "|"):
                    continue
                try:
                    stamp = datetime.fromisoformat(q["updated_at"]).date()
                    if stamp > now.date() or not verified(q, q["raw_evidence"]):
                        continue
                    origin = "enkorr" if source == "live" and q["source_url"].startswith(NEWS) else source
                    candidates.append((stamp, origin, key, q))
                except (KeyError, TypeError, ValueError):
                    logging.warning("Invalid quote for %s", key)
        if not candidates:
            print(brand, "missing")
            continue
        stamp = max(c[0] for c in candidates)
        selected = {}
        for day, source, key, quote in candidates:
            if day == stamp:
                selected.setdefault(key, (source, quote))
        for source in sorted({s for s, _ in selected.values()}):
            print(brand, f"{source}({stamp:%d.%m})")
        for key, (source, quote) in selected.items():
            if source != "cache":
                cache[key] = quote
            rows[key] = dict(quote, cached=source == "cache")
    if dry:
        TMP.mkdir(exist_ok=True)
        (TMP / "fuel_evidence.json").write_text(json.dumps(fresh, ensure_ascii=False, indent=2), "utf8")
    return rows
