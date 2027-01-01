"""Add shared control numbers without hiding the controls themselves."""

from __future__ import annotations

import math
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from .form_model import numbered
from .page_types import Control, Snapshot

_COLOURS = ("#c02245", "#175da8", "#087a54", "#8242ad")


def _png(image):
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def _box(action: Control, scale):
    box = action.get("box")
    if box is None and action.get("frame", 0) == 0 and action.get("rect"):
        rect = action["rect"]
        box = [rect[k] for k in ("x", "y", "w", "h")]
    if not box or len(box) != 4:
        return None
    x, y, w, h = [v * scale for v in box]
    if w <= 0 or h <= 0:
        return None
    return x, y, x + w, y + h


def _overlap(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))


def _ink(grey, tag):
    """Pixels that differ from the background of this place: the text a number would hide."""
    counts = grey.crop([round(v) for v in tag]).histogram()
    background = counts.index(max(counts))
    return sum(n for level, n in enumerate(counts) if abs(level - background) > 40)


def draw_marks(png: bytes, snap: Snapshot, *, scale: float) -> bytes:
    image = Image.open(BytesIO(png)).convert("RGB")
    grey = image.convert("L")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(1, round(12 * scale)))
    bounds = (0, 0, *image.size)
    boxes = {}
    for number, actions in numbered(snap).items():
        box = next((b for a in actions if (b := _box(a, scale)) is not None), None)
        if box and _overlap(box, bounds):
            boxes[number] = box
    tags = []
    pad, gap = max(1, round(2 * scale)), max(1, round(3 * scale))
    stroke = max(1, round(scale))
    colours = {number: _COLOURS[(int(number) - 1) % len(_COLOURS)] for number in boxes}
    # All outlines first: one drawn later could cross out a neighbour's number.
    for number, (x, y, r, b) in boxes.items():
        draw.rectangle(
            (x - stroke, y - stroke, r + stroke, b + stroke), outline=colours[number], width=stroke
        )
    for number, (x, y, r, b) in boxes.items():
        colour = colours[number]
        left, top, right, bottom = draw.textbbox((0, 0), number, font=font)
        width, height = right - left + 2 * pad, bottom - top + 2 * pad
        positions = [(x - gap - width, y), (x, y - gap - height), (r + gap, y), (x, b + gap)]
        if r - x > 5 * width and b - y > height:
            # The end of a wide field is usually empty; its label is not.
            positions.append((r - gap - width, (y + b - height) / 2))
        candidates = [
            (px, py, px + width, py + height)
            for px, py in positions
            if px >= 0 and py >= 0 and px + width <= image.width and py + height <= image.height
        ]
        if not candidates:
            # At the image edge, compare clamped positions instead of losing the number.
            candidates = []
            for px, py in positions:
                px = max(0, min(px, image.width - width))
                py = max(0, min(py, image.height - height))
                candidates.append((px, py, px + width, py + height))
        taken = [*(box for other, box in boxes.items() if other != number), *tags]
        own = 0 if len(positions) == 5 else 1

        def cost(tag):
            hidden = sum(_overlap(tag, box) for box in taken) + own * _overlap(tag, (x, y, r, b))
            return hidden + 4 * _ink(grey, tag)

        tag = min(candidates, key=cost)
        draw.rectangle(tag, fill=colour)
        draw.text((tag[0] + pad - left, tag[1] + pad - top), number, fill="white", font=font)
        tags.append(tag)
    return _png(image)


def black_out(png: bytes, boxes: list[list[float]], *, scale: float) -> bytes:
    """Cover fractional edges too, so no password pixels remain exposed."""
    image = Image.open(BytesIO(png)).convert("RGB")
    draw = ImageDraw.Draw(image)
    for box in boxes:
        if not box or len(box) != 4 or box[2] <= 0 or box[3] <= 0:
            continue
        x, y, w, h = [v * scale for v in box]
        left, top = max(0, math.floor(x) - 1), max(0, math.floor(y) - 1)
        right = min(image.width - 1, math.ceil(x + w) + 1)
        bottom = min(image.height - 1, math.ceil(y + h) + 1)
        if left <= right and top <= bottom:
            draw.rectangle((left, top, right, bottom), fill="black")
    return _png(image)
