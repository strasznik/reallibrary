#!/usr/bin/env python3
"""Writes the two synthetic comic pages used by the language-detection tests and the DEV OCR samples (0.41):

- ``ocr_page_ja.png``: drawn art with speech balloons of horizontal Japanese (kana and kanji); needs a Japanese
  font (Debian: fonts-ipafont-gothic);
- ``ocr_page_en_sfx.png``: drawn art with one short English balloon and big sound effects (sparse Latin text).

    backend/.venv/bin/python backend/tests/fixtures/make_ocr_pages.py [--ja-font PATH] [--latin-font PATH]

Made-up text only. The PNGs are committed, so the tests need tesseract, not the fonts.
"""

import argparse
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent


def _art(seed: int, w: int = 800, h: int = 1200) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    r = random.Random(seed)
    img = Image.new("L", (w, h), 235)
    d = ImageDraw.Draw(img)
    for _ in range(400):  # hatching
        x, y = r.randrange(w), r.randrange(h)
        d.line((x, y, x + r.randrange(-80, 80), y + r.randrange(-80, 80)), fill=r.randrange(0, 160), width=r.randrange(1, 4))
    for _ in range(25):  # round shapes: what the Japanese model likes to read as "の"
        x, y = r.randrange(w), r.randrange(h)
        d.ellipse((x, y, x + r.randrange(20, 120), y + r.randrange(20, 120)), outline=r.randrange(0, 120), width=3)
    for box in ((10, 10, w // 2 - 5, h // 2 - 5), (w // 2 + 5, 10, w - 10, h // 2 - 5), (10, h // 2 + 5, w - 10, h - 10)):
        d.rectangle(box, outline=0, width=6)
    return img, d


def japanese(font: str) -> Image.Image:
    img, d = _art(1)
    f = ImageFont.truetype(font, 30)
    balloons = [((60, 110), ["どうしたの？", "大丈夫だよ。"]), ((430, 290), ["早く行こう！", "まだ時間がある。"]),
                ((90, 760), ["お前は誰だ？", "ここで何をしている？", "答えなさい。"]), ((470, 900), ["明日また来る。", "約束だよ。"])]
    for (x, y), lines in balloons:
        d.rounded_rectangle((x - 30, y - 30, x + 300, y + 40 * len(lines) + 20), radius=40, fill=255, outline=0, width=3)
        for i, line in enumerate(lines):
            d.text((x, y + i * 40), line, font=f, fill=0)
    return img


def english_sfx(font: str) -> Image.Image:
    img, d = _art(3)
    big = ImageFont.truetype(font, 90)
    d.text((80, 700), "KRAKOOM!", font=big, fill=20)
    d.text((500, 200), "BLAM!", font=big, fill=40)
    d.ellipse((40, 60, 360, 170), fill=255, outline=0, width=3)
    d.text((80, 95), "LOOK OUT--!", font=ImageFont.truetype(font, 28), fill=0)
    return img


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--ja-font", default="/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf")
    ap.add_argument("--latin-font", default="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    args = ap.parse_args()
    for name, img in (("ocr_page_ja.png", japanese(args.ja_font)), ("ocr_page_en_sfx.png", english_sfx(args.latin_font))):
        img.quantize(16).save(HERE / name, optimize=True)
        print(HERE / name)


if __name__ == "__main__":
    main()
