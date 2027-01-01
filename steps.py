"""Kyiv slots, durable reservations and non-destructive numbered queues."""
import argparse
import json
import os
import re
import subprocess
import random
from html import escape
import cards
from course import caption
import sys
from datetime import datetime
from pathlib import Path
from schedule_kyiv import KYIV, TIMES, scheduled

import transport

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
CONTENT = ROOT / "content"
MEDIA = ROOT / "media"


def read(name):
    return json.loads((STATE / name).read_text("utf8"))


def save(changes, persist):
    files = []
    for name, value in changes.items():
        if not re.fullmatch(r"[a-z_]+\.json", name):
            raise ValueError("Invalid state file")
        path = STATE / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", "utf8")
        tmp.replace(path)
        files.append("state/" + name)
    if persist:
        for args in (["add", "--", *files],
                     ["commit", "-m", "Update delivery state", "--", *files],
                     ["pull", "--rebase", "origin", "main"],
                     ["push", "origin", "HEAD:main"]):
            subprocess.run(["git", *args], cwd=ROOT, check=True)


def pair(mode="steps"):
    folder, prefix, name = "steps", "step", "steps_state.json"
    state = read(name)
    if state.get("pending"):
        raise RuntimeError("Reconcile previous pending delivery first")
    pairs = {}
    for photo in (CONTENT / folder).glob(prefix + "_*.jpg"):
        match = re.fullmatch(prefix + r"_(\d{3,})", photo.stem)
        if match and photo.with_suffix(".txt").is_file() and photo.stat().st_size:
            pairs[int(match[1])] = photo
    number = state["next_step"]
    if number not in pairs:
        return None
    state["next_step"] = number + 1
    photo = pairs[number]
    post = photo.with_suffix(".txt")
    print(photo.name, "+", post.name)
    return caption(post.read_text("utf8").strip()), photo, None, {name: state}


def media(folder, state, once=False):
    files = sorted((p for p in (MEDIA / folder).iterdir()
                    if p.is_file() and p.suffix.lower() in {".png", ".jpg", ".jpeg"} and p.stat().st_size),
                   key=lambda p: (not p.stem.isdecimal(), int(p.stem) if p.stem.isdecimal() else 0, p.name))
    used = state.setdefault("published" if once else folder, [])
    seen = set(used)
    photo = next((p for p in files if p.name not in seen), None)
    if not photo and files and not once:
        photo = next((p for p in files if not used or p.name != used[-1]), files[0])
        used.clear()
    if photo:
        used.append(photo.name)
    return photo


def next_joke(state):
    lines = (ROOT / "jokes.txt").read_text("utf8").splitlines()
    index = state.get("index", 0)
    if index >= len(lines):
        return None
    state["index"] = index + 1
    return lines[index]


def next_advice(changes):
    # Both text slots consume the same non-overlapping sequence.
    state = changes["advice_state.json"] = read("advice_state.json")
    pool = json.loads((CONTENT / "advices_text.json").read_text("utf8"))
    item = pool[state["index"] % len(pool)]
    state["index"] += 1
    return item["text"]


# Wednesday posters include non-fiction titles in the pixels, without a text catalog.
# Reserve a separate fiction rotation for Wednesday evenings.
WEDNESDAY_AUTHORS = {
    "Стівен Кінг", "Харукі Муракамі", "Агата Крісті", "Артур Конан Дойл",
    "Дж.К. Ролінґ", "Кадзуо Ішіґуро", "Ольга Токарчук", "Макс Кідрук",
    "Чак Поланік", "Жуль Верн", "Айзек Азімов", "Ніл Ґейман", "Герберт Веллс",
    "Ю Несбьо", "Сергій Жадан", "Євгенія Кузнєцова", "Василь Шкляр", "Марія Матіос",
    "Френк Герберт", "Ден Браун", "Ребекка Ярос", "Себастьян Фітцек", "Сара Дж. Маас",
}


def evening_book(now, state):
    wednesday = now.weekday() == 2
    catalog = (ROOT / "books.txt").read_text("utf8").splitlines()
    pool = [line for line in catalog if (line.split("|")[1].strip() in WEDNESDAY_AUTHORS) == wednesday]
    key = "wednesday_index" if wednesday else "index"
    i = state.get(key, 0)
    state[key] = i + 1
    return pool[i % len(pool)]


def prepare(mode, now, dry):
    import main
    import morning

    if mode == "steps":
        return pair()
    changes = {}
    markup = photo = None
    if mode == "advice":
        advice = next_advice(changes)
        text, markup = main.advice_post(advice)
        photo = cards.advice_card(advice)
    elif mode == "photo_advice":
        state = changes["photo_advices_state.json"] = read("photo_advices_state.json")
        photo = media("infographics", state, once=True)
        if not photo:
            return None
        photo = cards.infographic(photo)
        text = ""
    elif mode == "morning":
        state = changes["morning_state.json"] = read("morning_state.json")
        photo = media("morning", state)
        last = read("fuel_last.json")
        cache = read("fuel_cache.json")
        rates, rows = morning.market(now, last, dry, cache)
        if rows:
            changes["fuel_cache.json"] = cache
            changes["fuel_last.json"] = {k: cache[k] for k in rows}
        text, stage, size = morning.format_post(now, rates, rows, last)
        if dry:
            print("Morning original:", size, "stage:", stage)
            morning.audit(rates, rows, last, now.date())
        markup = main.button("✨ Дізнатися, що чекає сьогодні", main.MINI_APP_URL)
    elif mode == "afternoon":
        state = changes["afternoon_state.json"] = read("afternoon_state.json")
        if now.weekday() == 2:
            photo = media("books", state)
            text = "📚 <b>КНИЖКОВА ПОЛИЦЯ</b>\n\n" + random.choice(main.BOOK_CAPTIONS)
        elif now.weekday() == 3:
            photo = media("cinema", state)
            text = main.get_cinema_premieres()
        else:
            text = random.choice(main.INTROS_ADVICES) + "\n└ " + escape(next_advice(changes))
    elif mode == "evening_book":
        state = changes["evening_book_state.json"] = read("evening_book_state.json")
        photo = media("parables", state)
        text, markup = main.book_post(evening_book(now, state))
    elif mode == "evening":
        state = changes["evening_state.json"] = read("evening_state.json")
        photo = media("evening", state)
        jokes = changes["jokes_state.json"] = read("jokes_state.json")
        joke = next_joke(jokes)
        if joke is None:
            raise RuntimeError("Add new jokes before the next evening post")
        text = main.evening_parts(now, joke)
    else:
        raise ValueError("Unknown slot")
    return text, photo, markup, changes


def delivery_plan(mode, text, photo, markup):
    if mode != "evening":
        actions = transport.plan(text, photo, markup, html=True)
        if mode == "steps" and len(actions) > 1:
            # Future exceptional steps: a reply contains only the body.
            actions[1:] = transport.plan(text.split("\n", 1)[1].strip(), html=True)
        return actions
    combined = "\n\n".join(text)
    if len(combined) <= (1024 if photo else 4096):
        return transport.plan(combined, photo, html=True)
    actions = []
    for index, part in enumerate(text):
        for method, data in transport.plan(part, photo if index == 0 else None, html=True):
            if index:
                data["disable_notification"] = True
            actions.append((method, data))
    return actions


def publish(mode, now, dry=False, persist=False, target=None):
    ledger = read("slots.json")
    key = f"{now.date()}:{TIMES[mode]}"
    if key in ledger and not dry:
        print(key, "already reserved or delivered")
        return
    if not dry and any(k.endswith(":" + TIMES[mode]) and v["status"] != "done" for k, v in ledger.items()):
        raise RuntimeError("Unconfirmed slot. Check channel and state/slots.json")
    item = prepare(mode, now, dry)
    if not item:
        print(key, "queue exhausted")
        return
    text, photo, markup, changes = item
    actions = delivery_plan(mode, text, photo, markup)
    print(key, mode, photo.name if photo else None, [m for m, _ in actions])
    if dry:
        for method, data in actions:
            body = data.get("caption", data.get("text", ""))
            plain = transport.plain(body) if data.get("parse_mode") else body
            print(method, "characters:", len(plain), "raw:", len(body))
            print(body)
            if "reply_markup" in data:
                print(data["reply_markup"])
        return
    if not os.getenv("TELEGRAM_TOKEN", "").strip():
        raise RuntimeError("Missing TELEGRAM_TOKEN")
    if target is not None:
        current = datetime.now(KYIV)
        if current.date() != target.date() or scheduled(current, mode) != mode:
            print("Outside scheduled window", key)
            return
    filename = photo.name if photo else None
    if mode == "photo_advice":
        filename = changes["photo_advices_state.json"]["published"][-1]
    record = ledger[key] = {"status": "reserved", "ids": [], "photo": filename}
    save({"slots.json": ledger}, persist)
    if target is not None and scheduled(datetime.now(KYIV), mode) != mode:
        del ledger[key]
        save({"slots.json": ledger}, persist)
        return
    for method, data in actions:
        if record["ids"] and photo and mode != "evening":
            data["reply_to_message_id"] = record["ids"][0]
        message_id = transport.send(method, data, photo)
        record["ids"].append(message_id)
        if len(record["ids"]) < len(actions):
            save({"slots.json": ledger}, persist)
    record["status"] = "done"
    save({"slots.json": ledger, **changes}, persist)
    if mode in ("morning", "evening", "advice") and os.getenv("VIBER_TOKEN"):
        from main import send_viber
        send_viber("\n\n".join(text) if isinstance(text, list) else text,
                   photo.relative_to(ROOT) if isinstance(photo, Path) else None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["auto", *TIMES], default="auto")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--persist-git", action="store_true")
    args = parser.parse_args()
    now = datetime.now(KYIV)
    guarded = args.scheduled or args.mode == "auto"
    mode = scheduled(now) if args.mode == "auto" else args.mode
    if not mode or (guarded and scheduled(now, mode) != mode):
        print("Outside scheduled slot", now.isoformat())
        return
    if args.dry_run:
        return publish(mode, now, dry=True)
    if not (os.getenv("PUBLISH_ENABLED") == "true" and os.getenv("GITHUB_ACTIONS") == "true"
            and args.persist_git):
        parser.error("Live delivery requires enabled Actions and durable state")
    lock = STATE / "delivery.lock"
    lock.touch(exist_ok=False)
    try:
        publish(mode, now, persist=True, target=now if guarded else None)
    finally:
        lock.unlink()


if __name__ == "__main__":
    sys.exit(main())
