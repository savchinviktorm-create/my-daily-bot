"""Resolve both triggers to the same job concurrency key, using only the standard library."""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

KYIV = ZoneInfo("Europe/Kyiv")
TIMES = {"morning": "08:08", "steps": "11:11", "advice": "13:13",
         "photo_advice": "15:00", "afternoon": "16:00",
         "evening_book": "17:17", "evening": "20:20"}


def scheduled(now, mode=None):
    now = now.astimezone(KYIV)
    for name in ([mode] if mode else reversed(TIMES)):
        hour, minute = map(int, TIMES[name].split(":"))
        late = (now.hour - hour) * 60 + now.minute - minute
        if name == "afternoon" and now.weekday() not in (2, 3):
            continue
        if 0 <= late <= 45:
            return name
    return None


def resolve(now, cron="", mode="auto"):
    if cron:
        for name, clock in TIMES.items():
            hour, minute = map(int, clock.split(":"))
            days = "3,4" if name == "afternoon" else "*"
            if cron == f"{minute} {hour} * * {days}":
                return name
        raise ValueError("Unknown schedule")
    if mode == "auto":
        return scheduled(now) or ""
    if mode not in TIMES:
        raise ValueError("Unknown mode")
    return mode


if __name__ == "__main__":
    slot = resolve(datetime.now(KYIV), os.environ["CRON"], os.environ["REQUESTED"])
    print("mode=" + slot)
