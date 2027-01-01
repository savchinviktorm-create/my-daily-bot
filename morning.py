"""Kyiv calendar and current quotes. Formatting is separate from network access."""
import calendar
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import escape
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
    endpoint = NBU.replace("?json", f"?date={now:%Y%m%d}&json") if url == NBU else url
    rates = fetch(endpoint, now)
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
            logging.warning("BTC %s failed (%s)", url.split("/")[2],
                            str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__)
    return "—"


def market(now, last, dry, cache):
    labels = {NBU: "🇺🇦 НБУ", PRIVAT: "🏦 Приват", MONO: "🐾 Моно"}
    lines = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        prices = pool.submit(fuel.prices, now, last, dry, cache)
        btc = pool.submit(bitcoin, now)
        banks = {url: pool.submit(bank, url, now) for url in labels}
        for url, task in banks.items():
            try:
                value = task.result()
            except Exception as exc:
                logging.warning("%s unavailable (%s)", labels[url], type(exc).__name__)
                value = "—"
            lines.append(f"{labels[url]}: {value}")
        lines.append("₿ BTC: " + btc.result())
        return "\n".join(lines), prices.result()


def format_post(day, rates, rows, last, quote_day=None):
    """Return Telegram HTML, compression stage and raw original length."""
    names, holidays, history = (data(k, day) for k in ("history", "Holiday", "Wiking"))
    day = day.date() if isinstance(day, datetime) else day
    days = (date(day.year + 1, 1, 1) - day).days

    def section(title, body):
        return f"<b>{title}</b>\n{escape(body, quote=False)}"

    def render(stage):
        head = f"📅 {day:%d.%m.%Y}"
        if days <= 60:
            head += f" · 🎄 До Нового року: {days} дн."
        event = min(history.split("; "), key=len) if stage >= 1 else history
        if stage >= 1 and len(event) > 140:
            event = event[:140].rsplit(" ", 1)[0].rstrip(".,:") + "…"
        festive = holidays
        if stage >= 2:
            items = re.split(r", (?![^()]*\))(?=[А-ЯІЇЄҐA-Z])", holidays)
            festive = ", ".join(items[:2])
        people = names.split(", ")
        named = ", ".join(people[:8]) + " та інші" if stage >= 3 and len(people) > 8 else names
        petrol = fuel.block(rows, last, arrows=stage < 5, day=quote_day or day)
        parts = [section("☀️ ДОБРОГО РАНКУ!", head), section("🎂 Іменини", named),
                 section("🎉 Свята", festive), section("📜 Цей день в історії", event),
                 section("💰 Курс валют", rates)]
        if petrol:
            title, body = petrol.split("\n", 1)
            parts.append(section(title, body.replace(" | ", "|") if stage >= 5 else body))
        parts.append(section("🔮 Гороскоп дня", "Ваш прогноз 👇" if stage >= 4 else
                             "Дізнайтеся, що чекає на вас сьогодні 👇"))
        return "\n\n".join(parts)

    original = len(transport.plain(render(0)))
    # The editorial default is one fact and up to two holidays.
    for stage in range(2, 6):
        text = render(stage)
        if len(transport.plain(text).encode("utf-16-le")) // 2 <= 1010:
            return text, stage, original
    raise ValueError("Calendar entry needs editorial review before delivery")


def audit(rates, rows, last, quote_day):
    from collections import Counter
    from datetime import timedelta
    days = [date(2028, 1, 1) + timedelta(days=i) for i in range(366)]
    stats = [format_post(d, rates, rows, last, quote_day) for d in days]
    print("366 days | raw >1024:", sum(n > 1024 for _, _, n in stats),
          "max raw:", max(n for _, _, n in stats), "stages:", dict(Counter(s for _, s, _ in stats)),
          "max final:", max(len(transport.plain(t)) for t, _, _ in stats))
    fuel.TMP.mkdir(exist_ok=True)
    (fuel.TMP / "calendar_lengths.csv").write_text("date;raw;final;stage\n" + "".join(
        f"{day};{n};{len(transport.plain(t))};{s}\n" for day, (t, s, n) in zip(days, stats)), "utf8")
