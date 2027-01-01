"""In-memory Telegram artwork. Files in media/ remain read-only."""
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

GLYPHS = "їієґЇІЄҐ’—«»"


def font(size, serif=False):
    names = ("georgia.ttf", "DejaVuSerif.ttf", "LiberationSerif-Regular.ttf") if serif else (
        "segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf")
    for name in names:
        try:
            face = ImageFont.truetype(name, size)
        except OSError:
            continue
        missing = bytes(face.getmask("\U0010ffff"))
        if all(bytes(face.getmask(ch)) != missing for ch in GLYPHS):
            return face
    raise RuntimeError("Install fonts-dejavu-core for Ukrainian cards")


def paragraphs(text):
    if text.startswith("Мудра бабуся в житті молодої мами"):
        return ("Мудра бабуся підтримує молоду маму й залишає за нею право вирішувати, що краще для дитини.\n\n"
                "У цей час мама особливо вразлива до оцінок. Навіть із добрих намірів легко перейти межу "
                "між допомогою та спробою взяти на себе її роль.\n\n"
                "Запитайте, яка допомога їй зараз потрібна, і дайте їй відповісти.")
    if len(text) < 170:
        return text
    cuts = [m.end() for m in re.finditer(r"[.?!;]|,(?= (?:бо|але|тому|і |коли|адже|а |якщо|щоб))", text)]
    cuts = [i for i in cuts if 60 < i < len(text) - 60]
    if not cuts:
        return text
    cut = min(cuts, key=lambda x: abs(len(text) / 2 - x))
    return text[:cut] + "\n\n" + text[cut:].lstrip()


def headline(text):
    if text.startswith("Мудра бабуся в житті молодої мами"):
        return "Як підтримати молоду маму й залишити їй право вибору?"
    if text.startswith("Сильний лайфхак для впливу"):
        return "Перш ніж переконувати людину, зрозумійте, що дає їй її позиція."
    if len(text) <= 110:
        return text
    first = re.split(r"(?<=[.!?])\s", text, 1)[0]
    if 24 <= len(first) <= 110:
        return first
    excerpt = text[:111].rsplit(" ", 1)[0]
    stops = [m.start() for m in re.finditer(r"[,;:]| — ", excerpt) if m.start() >= 48]
    if stops:
        excerpt = excerpt[:stops[-1]]
    return excerpt.rstrip(" ,.;:—") + "…" + ("»" if excerpt.count("«") > excerpt.count("»") else "")


def buffer(image, name):
    result = BytesIO()
    result.name = name
    image.save(result, "PNG")
    result.seek(0)
    return result


def advice_card(text):
    canvas = Image.new("RGB", (1200, 675))
    draw = ImageDraw.Draw(canvas)
    for y in range(675):
        draw.line((0, y, 1199, y), fill=(253-y*12//675, 248-y*19//675, 237-y*22//675))
    ink, accent = "#243C39", "#945137"
    draw.rounded_rectangle((29, 29, 1170, 645), 32, outline="#CBAE8E", width=2)
    draw.rounded_rectangle((393, 82, 807, 142), 30, fill=ink)
    draw.text((600, 110), "ПРОСТО ПРО СКЛАДНЕ", font=font(25), anchor="mm", fill="#FFF8E9")
    words = headline(text).split()
    for size in range(66, 31, -2):
        face = font(size, True)
        lines = [""]
        for word in words:
            trial = (lines[-1] + " " + word).strip()
            if face.getlength(trial) > 985:
                lines.append(word)
            else:
                lines[-1] = trial
        if len(lines) * size * 1.23 <= 325 and all(face.getlength(line) <= 985 for line in lines):
            break
    else:
        raise ValueError("Headline too wide")
    # Balance short last lines without breaking words.
    for i in range(len(lines)-1, 0, -1):
        while " " in lines[i-1]:
            prev, word = lines[i-1].rsplit(" ", 1)
            tail = word + " " + lines[i]
            if face.getlength(tail) >= face.getlength(lines[i-1]):
                break
            lines[i-1], lines[i] = prev, tail
    for i, line in enumerate(lines):
        draw.text((600, 337 + (i-(len(lines)-1)/2)*size*1.23), line, font=face, anchor="mm", fill=ink)
    for x in (489, 626):
        draw.line((x, 536, x+85, 536), fill=accent, width=2)
    draw.polygon([(600,524),(608,536),(600,548),(592,536)], fill=accent)
    draw.text((600, 586), "@prostir_kor", font=font(24), anchor="mm", fill=accent)
    return buffer(canvas, "advice.png")


def infographic(path: Path):
    with Image.open(path) as image:
        if image.width * 5 >= image.height * 4:
            return path
        # Round up, never down: leave the original pixels intact even at odd heights.
        unit = (image.height + 4) // 5
        size = (unit*4, unit*5)
        original = image.convert("RGB")
        backdrop = ImageOps.fit(original, size).filter(ImageFilter.GaussianBlur(unit/7))
        backdrop = ImageEnhance.Brightness(backdrop).enhance(.75)
        backdrop.paste(original, ((size[0]-image.width)//2, (size[1]-image.height)//2))
        return buffer(backdrop, path.stem + ".png")
