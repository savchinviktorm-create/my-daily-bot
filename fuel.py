"""Fuel quotes from this run only. Evidence is extracted visible page text."""
from datetime import datetime
from pathlib import Path
from html import escape
import json
import logging
import os
import re
import sys
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import Error as BrowserError, sync_playwright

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
        response = transport.get(url, timeout=(4, 10), allow_redirects=False)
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


def parse_okko(body, rows, last, stamp):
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
            add(rows, last, "ОККО", fuel_name(label), str(item.get("price")), OKKO_API,
                stamp, evidence, body)


def browser_options():
    if sys.platform == "win32" and Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists():
        return {"channel": "chrome"}
    return {}


def rendered_okko():
    # The rendered price board separates hryvnias and kopecks, and uses logos for labels.
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **browser_options())
        try:
            page = browser.new_page(locale="uk-UA", service_workers="block")
            page.route("**/*", lambda r: r.continue_() if
                       (urlsplit(r.request.url).hostname or "").endswith(".okko.ua")
                       and r.request.resource_type not in ("media", "font", "image") else r.abort())
            with page.expect_response(lambda r: r.url == OKKO_API and r.ok, timeout=18000) as result:
                page.goto(OFFICIAL[0], wait_until="domcontentloaded", timeout=18000)
            return result.value.text()
        finally:
            browser.close()


def official(rows, last, now):
    stamp = now.isoformat(timespec="minutes")
    for brand, url in zip(NETWORKS, OFFICIAL):
        if brand == "ОККО":
            try:
                parse_okko(rendered_okko(), rows, last, stamp)
            except BrowserError:
                logging.warning("OKKO browser unavailable, trying the official JSON")
            if sum(k.startswith("ОККО|") for k in rows) < 4:
                try:
                    body = transport.get(OKKO_API, allow_redirects=False, timeout=(4, 10)).content.decode("utf8")
                    parse_okko(body, rows, last, stamp)
                except (RuntimeError, UnicodeError) as exc:
                    logging.warning("OKKO JSON: %s", exc)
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
                          headers={"Authorization": "Bearer " + key}, allow_redirects=False).json()


def ask(prompt, data):
    result = deepseek("chat/completions", {
        "model": "deepseek-flash", "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]})
    return result["choices"][0]["message"]["content"].strip()


def search(now, rows, last):
    # Only allow a current, dated table with independently verifiable rows.
    result = deepseek("tools/search", {"query": "site:enkorr.ua роздрібні ціни ОККО БРСМ WOG -site:minfin.com.ua"})
    for hit in result.get("results", [])[:5]:
        url = hit.get("url", "")
        if not allowed(url) or not re.fullmatch(r"https://enkorr.ua/(uk|ru)/news/[\w-]+/\d+", url):
            continue
        page = deepseek("tools/fetch", {"url": url})
        content = page.get("content", "")
        if not content or "minfin.com.ua" in content.lower():
            continue
        parse_table(download(url), url, now, rows, last)
        # Markdown returned by Fetch. Do not trust generated values or column order.
        lines = [x.strip() for x in content.splitlines() if "|" in x]
        for i, header in enumerate(lines):
            if not re.search(r"А-95\s*\|+\s*ДП\s*\|+\s*LPG", header):
                continue
            for j in range(i+1, min(i+4, len(lines))):
                dates = re.findall(r"\b\d\d\.\d\d\.\d\d\b", lines[j])
                if len(dates) != 3 or len(set(dates)) != 1:
                    continue
                date = datetime.strptime(dates[0], "%d.%m.%y").date()
                if not 0 <= (now.date() - date).days <= 1:
                    continue
                for line in lines[j+1:]:
                    cells = [x.strip() for x in line.strip("|").split("|")]
                    if len(cells) != 7:
                        break
                    if cells[0] in NETWORKS:
                        for fuel, token in zip(FUELS[1:], cells[1::2]):
                            add(rows, last, cells[0], fuel, token, url, date.isoformat(), line, content)


def enough(rows):
    return len({key.split("|")[0] for key in rows}) >= 2


def collect(now, last):
    rows = {}
    official(rows, last, now)
    visited = set()
    for index in [NEWS, NEWS+"/2", NEWS+"/3"]:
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


def caption(rows):
    fallback = "Порівняйте ціни перед поїздкою. На окремих АЗС вони можуть відрізнятися."
    if os.getenv("DEEPSEEK_API_KEY"):
        try:
            text = ask("Одне коротке запрошення порівняти пальне українською за цим JSON. "
                       "Без цифр, посилань, назв, прогнозів чи додаткових тверджень.", rows)
            if re.fullmatch(r"[А-ЯІЇЄҐа-яіїєґ’ ,—-]{12,110}[.!]", text) and "порівня" in text.lower():
                return text
        except (RuntimeError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            logging.warning("Template caption used")
    return fallback


def render(rows, last, now, target):
    grid = ""
    for i, brand in enumerate(NETWORKS):
        grid += f'<section><strong class="b{i}">{brand}</strong>'
        for fuel in FUELS:
            key = brand + "|" + fuel
            if key not in rows:
                grid += '<div class="missing">—</div>'
                continue
            price = rows[key]["price"]
            prices = [r["price"] for k,r in rows.items() if k.split("|")[1] == fuel]
            best = "best" if len(prices)>1 and price == min(prices) else ""
            prev = last.get(key, {}).get("price")
            delta = "" if prev is None else "=" if price == prev else (
                ("▲ " if price > prev else "▼ ") + f"{abs(price-prev):.2f}".replace(".", ","))
            grid += f'<div class="{best}">{price:.2f}<small>{delta}</small></div>'.replace(".", ",")
        grid += "</section>"
    sources = sorted({urlsplit(v["source_url"]).hostname + " · " +
                      datetime.fromisoformat(v["updated_at"]).strftime("%d.%m") for v in rows.values()})
    html = (ROOT / "templates/fuel_card.html").read_text("utf8")
    html = html.replace("{{grid}}", grid).replace("{{sources}}", escape("   /   ".join(sources)))
    html = html.replace("{{date}}", now.strftime("%d.%m.%Y   •   %H:%M"))
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, **browser_options())
        page = browser.new_page(viewport={"width":1080, "height":1350})
        page.set_content(html)
        page.screenshot(path=str(target))
        browser.close()


def prepare(now, last, dry):
    TMP.mkdir(exist_ok=True)
    path = TMP / ("fuel_preview.png" if dry else "fuel_today.png")
    rows = collect(now, last)
    if dry:
        (TMP / "fuel_evidence.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf8")
    if not enough(rows):
        logging.error("Fewer than two verified networks. Skipping fuel slot.")
        return None
    render(rows, last, now, path)
    return caption(rows), path, None, {"fuel_last.json": rows}
