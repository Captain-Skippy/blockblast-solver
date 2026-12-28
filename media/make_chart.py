"""Render the single-scale share image. Requires Pillow, fonttools and brotli."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
import json

from PIL import Image, ImageDraw, ImageFont
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

DOCS = Path(__file__).resolve().parents[1] / 'docs'
ET = ZoneInfo('America/New_York')
PAPER, GOLD, INK = '#fcf8ed', '#ffca43', '#10121f'
PALE = '#bdc5e1'
S = 2
WIDTH, HEIGHT = 1600, 840


@lru_cache(maxsize=20)
def typeface(size, weight):
    font = TTFont(DOCS / 'fonts/geist.woff2')
    font.flavor = None
    data = BytesIO()
    instantiateVariableFont(font, {'wght':weight}, inplace=True).save(data)
    data.seek(0)
    return ImageFont.truetype(data, size*S)


def label(draw, x, y, text, size, weight=550, color=PAPER, tracking=-.035):
    font = typeface(size, weight)
    for char in text:
        draw.text((round(x*S), y*S), char, fill=color, font=font, anchor='ls')
        x += font.getlength(char)/S + tracking * size


def main():
    doc = json.loads((DOCS / 'data/games.json').read_text())
    days = json.loads((DOCS / 'data/days.json').read_text())
    run = next(g for g in doc['games'] if g['g'] == 51)
    start = run['pts'][0][0]
    end = days[-1]['t']
    high = days[-1]['score'] / 1e9
    elapsed = (end - start) // 86400
    points = [(start, 0)] + [(d['t'], (d['score'] or d['estimate']) / 1e9) for d in days]
    left, right, top, base = 82, 1500, 102, 692

    def point(t, score):
        return (round(S*(left+(right-left)*(t-start)/(end-start))),
                round(S*(base-(base-top)*score/high)))

    # One game. Calendar time and score are both linear.
    image = Image.new('RGB', (WIDTH*S, HEIGHT*S), INK)
    draw = ImageDraw.Draw(image)
    curve = [point(t, v) for t, v in points]
    mask = Image.new('L', image.size)
    ImageDraw.Draw(mask).polygon(curve+[(right*S, base*S), (curve[0][0], base*S)], fill=255)
    mosaic = Image.new('RGB', image.size, '#202964')
    cells = ImageDraw.Draw(mosaic)
    for x in range(right-27, curve[0][0]//S-31, -31):
        for y in range(base-29, top-32, -31):
            k = (base-y)/(base-top)
            color = (round(53+67*k), round(64+73*k), round(184+66*k))
            cells.rounded_rectangle((x*S, y*S, (x+27)*S, (y+27)*S), radius=5*S, fill=color)
    image.paste(mosaic, mask=mask)
    draw.line([(left*S, base*S), (right*S, base*S)], fill='#616784', width=3*S)
    draw.line(curve, fill=GOLD, width=S*11, joint='curve')
    x, y = curve[-1]
    for r, c in [(36, '#4b4133'), (26, INK), (19, GOLD)]:
        draw.rounded_rectangle((x-r*S, y-r*S, x+r*S, y+r*S), radius=r*S//3, fill=c)

    label(draw, 78, 113, f"{elapsed} days into one game of Block Blast", 57, 540)
    label(draw, 68, 286, f"{high / 1000:.2f} trillion", 162, 680, GOLD, -.05)
    label(draw, 78, 380, "My best by hand was 1.2 million", 50, 500, PALE)
    for t, dx in [(start, -4), ((start+end)/2, -78), (end, -134)]:
        x=point(t, 0)[0]
        draw.line([(x, (base+7)*S), (x, (base+21)*S)], fill='#8086a0', width=3*S)
        label(draw, x/S+dx, 779, datetime.fromtimestamp(t, ET).strftime('%b %d'), 46, 520, PAPER)
    out = Path(__file__).with_name('record-progression.png')
    image.resize((WIDTH,HEIGHT), Image.Resampling.LANCZOS).save(out)
    (DOCS/'media'/out.name).write_bytes(out.read_bytes())


if __name__ == '__main__':
    main()
