"""HTTP and Telegram delivery. Never log URLs containing credentials."""
import json
import os
import re
import time
from html import unescape
from pathlib import Path

import requests


class DeliveryUnknown(RuntimeError):
    pass


def request(method, url, **kwargs):
    kwargs.setdefault("timeout", (6, 25))
    attempts = kwargs.pop("attempts", 4)
    for i in range(attempts):
        delay = 2 ** i
        try:
            response = requests.request(method, url, **kwargs)
            status = response.status_code
            if status == 429:
                try:
                    delay = max(delay, int(response.headers.get("Retry-After") or
                                           response.json()["parameters"]["retry_after"]))
                except (ValueError, TypeError, KeyError):
                    pass
            elif status < 500:
                if 200 <= status < 300:
                    return response
                raise RuntimeError(f"HTTP {status}")
        except requests.ConnectTimeout:
            status = "connect timeout"
        except (requests.Timeout, requests.ConnectionError) as exc:
            if method == "POST" and ("telegram.org/" in url or "viber.com/" in url):
                raise DeliveryUnknown("Connection lost. Verify delivery before retry.") from None
            status = type(exc).__name__
        except requests.RequestException:
            raise RuntimeError("HTTP request failed") from None
        if i < attempts - 1:
            print(f"HTTP {status}, retry in {delay}s")
            time.sleep(delay)
    raise RuntimeError(f"HTTP {status} after {attempts} attempts")


def get(url, **kwargs):
    return request("GET", url, **kwargs)


def post(url, **kwargs):
    return request("POST", url, **kwargs)


def head(url, **kwargs):
    return request("HEAD", url, **kwargs)


def chunks(text):
    while len(text) > 4096:
        for sep in ("\n\n", "\n", " "):
            end = text.rfind(sep, 0, 4096)
            if end > 0:
                break
        if end <= 0:
            end = 4096
        yield text[:end].rstrip()
        text = text[end:].lstrip()
    if text:
        yield text


def plain(text):
    return unescape(re.sub(r"<[^>]+>", "", text)).replace("\xa0", " ")


def plan(text, photo=None, markup=None, html=False):
    text = text.strip()
    if not text and photo:
        return [('sendPhoto', {})]
    if not text:
        raise ValueError("Empty Telegram post")
    common = {"parse_mode": "HTML"} if html else {}
    actions = []
    if photo:
        fits = len(plain(text) if html else text) <= 1024
        caption = text if fits else text.splitlines()[0]
        if not fits and len(caption) > 1024:
            caption = " ".join(unescape(re.sub("<[^>]+>", "", caption)).split())[:100] + "…"
            common = {}
        actions.append(("sendPhoto", dict(common, caption=caption)))
        if fits:
            text = ""
    if html and len(text) > 4096:
        text = unescape(re.sub("<[^>]+>", "", text))
        common = {}
    for part in chunks(text):
        actions.append(("sendMessage", dict(common, text=part)))
    if markup:
        actions[-1][1]["reply_markup"] = json.dumps(markup, ensure_ascii=False)
    return actions


def send(method, data, photo=None):
    token = os.environ["TELEGRAM_TOKEN"].strip()
    if not token:
        raise RuntimeError("Missing TELEGRAM_TOKEN")
    files = None
    if method == "sendPhoto":
        payload = photo.getvalue() if hasattr(photo, "getvalue") else Path(photo).read_bytes()
        name = photo.name if hasattr(photo, "getvalue") else Path(photo).name
        files = {"photo": (name, payload, "image/png" if name.lower().endswith(".png") else "image/jpeg")}
    response = post(f"https://api.telegram.org/bot{token}/{method}",
                    data={"chat_id": "@prostir_kor", **data}, files=files, timeout=(8, 40))
    try:
        return response.json()["result"]["message_id"]
    except (KeyError, TypeError, ValueError):
        raise DeliveryUnknown("Telegram did not confirm delivery") from None
