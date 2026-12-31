"""Kyiv calendar and current quotes. Formatting is separate from network access."""
import calendar
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import escape, unescape
from pathlib import Path

import fuel
import transport

ROOT = Path(__file__).resolve().parent
NBU = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?json"
PRIVAT = "https://api.privatbank.ua/p24api/pubinfo?exchange&json&coursid=11"
MONO = "https://api.monobank.ua/bank/currency"
BTC = ("https://api.binance.com/api/v3/ticker/price?symbol=BTCUSDT",
       "https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT",
       "https://api.bybit.com/v5/market/tickers?category=spot&symbol=BTCUSDT")
DIVIDER = "✨ ✨ ✨ ✨ ✨"


@lru_cache
def calendar_rows(name):
    path = ROOT / ("history.txt" if name == "history" else name)
    return {line[:5]: line[6:].strip() for line in path.read_text("utf8").splitlines()}


def data(name, day):
    key = day.strftime("%m-%d")
    value = calendar_rows(name)[key]
    if name == "Holiday" and key == "02-28" and calendar.isleap(day.year):
        value = value.removesuffix(", Міжнародний день рідкісних захворювань")
    return value


def fetch(url, now):
    response = transport.get(url, timeout=6, headers={"Cache-Control": "no-cache"})
    # A fresh HTTP response is the only timestamp on the Privat and Binance tickers.
    stamp = parsedate_to_datetime(response.headers["Date"])
    if abs(now.timestamp() - stamp.timestamp()) > 900:
        raise ValueError("stale HTTP response")
    return response.json()


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError("invalid rate")
    return value


def bank(url, now):
    rates = fetch(url, now)
    values = []
    for code, number in (("USD", 840), ("EUR", 978)):
        if url == NBU:
            item = next(x for x in rates if x["cc"] == code)
            if item["exchangedate"] != now.strftime("%d.%m.%Y"):
                raise ValueError("wrong NBU date")
            quote = f"{positive(item['rate']):.2f}"
        else:
            if url == MONO:
                item = next(x for x in rates if x["currencyCodeA"] == number and x["currencyCodeB"] == 980)
                if not -900 <= now.timestamp() - item["date"] <= 86400:
                    raise ValueError("stale Mono quote")
                buy, sell = item["rateBuy"], item["rateSell"]
            else:
                item = next(x for x in rates if x["ccy"] == code and x["base_ccy"] == "UAH")
                buy, sell = item["buy"], item["sale"]
            quote = f"{positive(buy):.2f}/{positive(sell):.2f}"
        values.append(f"{code} {quote}")
    return " | ".join(values)


def bitcoin(now):
    for url in BTC:
        try:
            obj = fetch(url, now)
            item = obj if "price" in obj else obj["result"]["list"][0]
            if item["symbol"] == "BTCUSDT":
                price = positive(item.get("price", item.get("lastPrice")))
                return f"{price:,.2f} USDT".replace(",", " ")
        except Exception as exc:
            logging.warning("BTC feed failed (%s)", type(exc).__name__)
    return "—"


def market(now, last, dry):
    labels = {NBU: "🇺🇦 НБУ", PRIVAT: "🏦 ПриватБанк", MONO: "🐾 Монобанк"}
    lines = ["💰 КУРС ВАЛЮТ"]
    with ThreadPoolExecutor(max_workers=5) as pool:
        prices = pool.submit(fuel.prices, now, last, dry)
        btc = pool.submit(bitcoin, now)
        banks = {url: pool.submit(bank, url, now) for url in labels}
        for url, task in banks.items():
            try:
                value = task.result()
            except Exception as exc:
                logging.warning("%s unavailable (%s)", labels[url], type(exc).__name__)
                value = "—"
            lines.append(f"{labels[url]}: {value}")
        lines.append("₿ Bitcoin (BTC): " + btc.result())
        return "\n".join(lines), prices.result()


def format_post(day, rates, rows, last, quote_day=None):
    """Return Telegram HTML, compression stage and raw original length."""
    names, holidays, history = (data(k, day) for k in ("history", "Holiday", "Wiking"))
    day = day.date() if isinstance(day, datetime) else day
    days = (date(day.year + 1, 1, 1) - day).days

    def render(stage, event):
        divider = DIVIDER if stage == 0 else "✨"
        wish = "Ваше привітання сьогодні дуже чекають! 🧸" if stage < 3 else "Привітайте! 🧸"
        signs = "└ Дізнайся астрологічний прогноз і отримай своє особисте передбачення на день." if stage < 2 else ""
        parts = [
            "🌅 ДОБРОГО РАНКУ!", f"📅 Сьогодні: {day:%d.%m.%Y}", divider,
            f"🎂 Іменини сьогодні святкують:\n└ {names}", wish,
            "🎉 Свята: " + holidays, "📜 Цей день в історії: " + event, divider,
            rates, fuel.block(rows, last, arrows=stage == 0, day=quote_day or day),
            f"🎄 До Нового Року: {days} дн.", divider,
            "🔮 ТВІЙ ПЕРСОНАЛЬНИЙ ГОРОСКОП ТА ПЕРЕДБАЧЕННЯ", signs]
        text = "\n".join(part for part in parts if part)
        if stage == 1 or stage >= 3:
            text = text.replace(" | ", "|").replace("└ ", "")
        if stage >= 3:
            text = text.replace("Іменини сьогодні святкують:", "Іменини:")
        return text

    def fits(text):
        return len(text.encode("utf-16-le")) // 2 <= 1024

    original = render(0, history)
    for stage in range(4):
        text = render(stage, history)
        if fits(text):
            return escape(text, quote=False), stage, len(original)
    for end in reversed(list(re.finditer(r"\s+", history))):
        text = render(3, history[:end.start()].rstrip(";,.:") + "…")
        if fits(text):
            return escape(text, quote=False), 4, len(original)
    return escape(original, quote=False), 5, len(original)


def audit(rates, rows, last, quote_day):
    from collections import Counter
    from datetime import timedelta
    days = [date(2028, 1, 1) + timedelta(days=i) for i in range(366)]
    stats = [format_post(d, rates, rows, last, quote_day) for d in days]
    print("366 days | raw >1024:", sum(n > 1024 for _, _, n in stats),
          "max raw:", max(n for _, _, n in stats), "stages:", dict(Counter(s for _, s, _ in stats)),
          "max final:", max(len(unescape(t)) for t, _, _ in stats))
    fuel.TMP.mkdir(exist_ok=True)
    (fuel.TMP / "calendar_lengths.csv").write_text("date;raw;final;stage\n" + "".join(
        f"{day};{n};{len(unescape(t))};{s}\n" for day, (t, s, n) in zip(days, stats)), "utf8")
