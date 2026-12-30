"""Kyiv slots, durable reservations and non-destructive numbered queues."""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import transport

ROOT = Path(__file__).resolve().parent
STATE = ROOT / "state"
CONTENT = ROOT / "content"
KYIV = ZoneInfo("Europe/Kyiv")
TIMES = {"fuel": "07:45", "morning": "08:08", "steps": "11:11",
         "advice": "13:13", "photo_advice": "16:00", "evening": "20:20"}


def scheduled(now, mode=None):
    now = now.astimezone(KYIV)
    # The morning and fuel windows overlap. Actions always specifies its own mode.
    for name in ([mode] if mode else reversed(TIMES)):
        hour, minute = map(int, TIMES[name].split(":"))
        late = (now.hour - hour) * 60 + now.minute - minute
        if 0 <= late <= 45 and not (name == "photo_advice" and now.weekday() in (2, 3)):
            return name
    return None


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


def pair(mode):
    course = mode == "steps"
    folder, prefix, name = (("steps", "step", "steps_state.json") if course else
                            ("photo_advices", "advice", "photo_advices_state.json"))
    state = read(name)
    if state.get("pending"):
        raise RuntimeError("Reconcile previous pending delivery first")
    sent = set(state.get("published", []))
    pairs = {}
    for photo in (CONTENT / folder).glob(prefix + "_*.jpg"):
        match = re.fullmatch(prefix + r"_(\d{3,})", photo.stem)
        if match and photo.with_suffix(".txt").is_file() and photo.stat().st_size:
            pairs[int(match[1])] = photo
    if course:
        number = state["next_step"]
        if number not in pairs:
            return None
        state["next_step"] = number + 1
    else:
        number = min(pairs.keys() - sent, default=None)
        if number is None:
            return None
        state["published"] = sorted(sent | {number})
    photo = pairs[number]
    post = photo.with_suffix(".txt")
    print(photo.name, "+", post.name)
    return post.read_text("utf8").strip(), photo, None, {name: state}


def prepare(mode, now, dry):
    if mode in ("steps", "photo_advice"):
        return pair(mode)
    if mode == "fuel":
        import fuel
        return fuel.prepare(now, read("fuel_last.json"), dry)
    from main import make_post
    hour, minute = map(int, TIMES[mode].split(":"))
    slot_time = now.replace(hour=hour, minute=minute)
    if mode == "advice":
        pool = json.loads((CONTENT / "advices_text.json").read_text("utf8"))
        state = read("advice_state.json")
        item = pool[state["index"] % len(pool)]
        print("Advice", item["id"])
        state["index"] += 1
        return (*make_post(slot_time, advice=item["text"]), {"advice_state.json": state})
    return (*make_post(slot_time), {})


def publish(mode, now, dry=False, persist=False, target=None):
    ledger = read("slots.json")
    key = f"{now.date()}:{TIMES[mode]}"
    if key in ledger and not dry:
        print(key, "already reserved or delivered")
        return
    if not dry and any(k.endswith(":" + TIMES[mode]) and v["status"] != "done"
                       for k, v in ledger.items()):
        raise RuntimeError("Unconfirmed slot. Check channel and state/slots.json")
    item = prepare(mode, now, dry)
    if not item:
        print("queue empty / waiting for next wave" if mode != "fuel" else "No verified fuel card")
        return
    text, photo, markup, changes = item
    actions = transport.plan(text, photo, markup, mode in ("morning", "advice", "evening"))
    print(key, mode, photo, len(text), text.splitlines()[0], [m for m, _ in actions])
    if dry:
        return
    if not os.getenv("TELEGRAM_TOKEN", "").strip():
        raise RuntimeError("Missing TELEGRAM_TOKEN")
    if target is not None:
        time.sleep(max(0, (target - datetime.now(KYIV)).total_seconds()))
        current = datetime.now(KYIV)
        if current.date() != target.date() or scheduled(current, mode) != mode:
            print("Missed Kyiv slot, no delivery", key)
            return
    record = ledger[key] = {"status": "reserved", "ids": [], "photo": Path(photo).name if photo else None}
    save({"slots.json": ledger}, persist)
    if target is not None and scheduled(datetime.now(KYIV), mode) != mode:
        del ledger[key]
        save({"slots.json": ledger}, persist)
        print("Reservation took too long, no delivery", key)
        return
    for method, data in actions:
        if record["ids"] and photo:
            data["reply_to_message_id"] = record["ids"][0]
        message_id = transport.send(method, data, photo)
        record["ids"].append(message_id)
        if len(record["ids"]) < len(actions):
            save({"slots.json": ledger}, persist)
    record["status"] = "done"
    save({"slots.json": ledger, **changes}, persist)
    if mode == "fuel":
        photo.unlink(missing_ok=True)
    if mode in ("morning", "evening", "advice") and os.getenv("VIBER_TOKEN"):
        from main import send_viber
        send_viber(text, photo)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=TIMES)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--scheduled", action="store_true")
    parser.add_argument("--persist-git", action="store_true")
    args = parser.parse_args()
    now = datetime.now(KYIV)
    target = now
    if args.scheduled and args.mode and not args.dry_run:
        hour, minute = map(int, TIMES[args.mode].split(":"))
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        delay = (target - now).total_seconds()
        if not -46 * 60 < delay <= 420 or scheduled(target, args.mode) != args.mode:
            print("Outside scheduled window", now.isoformat())
            return
        # Fetch external data before the slot so a slow site cannot shift delivery.
        if delay > 100:
            time.sleep(delay - 100)
            now = datetime.now(KYIV)
    mode = args.mode or scheduled(now)
    if not mode or (args.scheduled and mode != scheduled(target, mode)):
        print("Outside scheduled slot", now.isoformat())
        return
    if not args.dry_run and not args.scheduled:
        parser.error("Live delivery requires --scheduled")
    if args.persist_git and os.getenv("GITHUB_ACTIONS") != "true":
        parser.error("Git persistence is only available in Actions")
    if args.dry_run:
        return publish(mode, now, dry=True)
    lock = STATE / "delivery.lock"
    lock.touch(exist_ok=False)
    try:
        publish(mode, now, persist=args.persist_git, target=target)
    finally:
        lock.unlink()


if __name__ == "__main__":
    sys.exit(main())
