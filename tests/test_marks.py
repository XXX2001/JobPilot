from io import BytesIO

from PIL import Image, ImageDraw

from backend.applier.harness.form_model import numbered
from backend.applier.harness.marks import black_out, draw_marks


def png(size=(400, 240)):
    out = BytesIO()
    Image.new("RGB", size, "white").save(out, format="PNG")
    return out.getvalue()


def test_password_box_is_black():
    result = Image.open(
        BytesIO(
            black_out(png(), [[10.2, 20.3, 12.1, 5.2], [-3, -2, 5, 4], [50, 50, 0, 3]], scale=2)
        )
    )
    assert result.size == (400, 240)
    for point in [(19, 39), (46, 52), (20, 40), (0, 0)]:
        assert result.getpixel(point) == (0, 0, 0)
    assert result.getpixel((60, 60)) == result.getpixel((100, 100)) == (255, 255, 255)


def test_marks_match_list_numbers_with_device_scale_two(monkeypatch):
    actions = [
        {"node": 1, "kind": "click", "label": "Yes", "box": [50, 30, 8, 8]},
        {
            "node": 2,
            "kind": "select",
            "label": "Name → Mira",
            "value": "Mira",
            "box": [90, 60, 50, 20],
        },
        {
            "node": 2,
            "kind": "select",
            "label": "Name → Ivo",
            "value": "Ivo",
            "box": [90, 60, 50, 20],
        },
    ]
    calls = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kw):
        calls.append((xy, text, kw["font"].size))
        return original(self, xy, text, *args, **kw)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    result = Image.open(BytesIO(draw_marks(png(), {"actions": actions}, scale=2)))
    assert result.size == (400, 240)
    assert [c[1] for c in calls] == list(numbered({"actions": actions})) == ["1", "2"]
    assert all(size >= 20 for _, _, size in calls)
    assert all(x < box[0] * 2 for ((x, _), _, _), box in zip(calls, [a["box"] for a in actions]))
    assert result.getpixel((99, 59)) != (255, 255, 255)
    assert result.getpixel((108, 68)) == (255, 255, 255)  # Radio interior stays visible.


def test_mark_placement_avoids_controls_and_clips(monkeypatch):
    actions = [
        {"node": 1, "kind": "fill", "label": "One", "box": [70, 50, 30, 15]},
        {"node": 2, "kind": "fill", "label": "Two", "box": [35, 40, 30, 30]},
        {"node": 3, "kind": "fill", "label": "Outside", "box": [500, 10, 20, 20]},
        {
            "node": 4,
            "frame": 1,
            "kind": "fill",
            "label": "Frame rect",
            "rect": {"x": 1, "y": 1, "w": 10, "h": 10},
        },
        {
            "node": 5,
            "kind": "fill",
            "label": "Main rect",
            "rect": {"x": 1, "y": 100, "w": 10, "h": 10},
        },
    ]
    calls = []
    original = ImageDraw.ImageDraw.text

    def record(self, xy, text, *args, **kw):
        calls.append((xy, text))
        return original(self, xy, text, *args, **kw)

    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    draw_marks(png(), {"actions": actions}, scale=1)
    assert [text for _, text in calls] == ["1", "2", "5"]
    assert calls[0][0][1] < 40 or calls[0][0][0] > 100
    assert all(0 <= x < 400 and 0 <= y < 240 for (x, y), _ in calls)


def test_tiny_radio_interior_remains_visible():
    a = {"node": 1, "kind": "click", "role": "radio", "label": "Yes", "box": [50, 30, 2, 2]}
    result = Image.open(BytesIO(draw_marks(png(), {"actions": [a]}, scale=2)))
    assert all(
        result.getpixel((x, y)) == (255, 255, 255) for x in range(100, 104) for y in range(60, 64)
    )


def test_number_does_not_hide_the_field_label():
    page = Image.new("RGB", (400, 100), "white")
    ImageDraw.Draw(page).rectangle((10, 30, 96, 50), fill="black")  # a label touching its field
    source = BytesIO()
    page.save(source, format="PNG")
    field = {
        "node": 1, "frame": 0, "kind": "fill", "label": "Name", "role": "textbox",
        "rect": {"x": 100, "y": 28, "w": 200, "h": 24},
    }  # fmt: skip
    marked = Image.open(BytesIO(draw_marks(source.getvalue(), {"actions": [field]}, scale=1)))
    assert marked.crop((10, 30, 97, 51)).getextrema() == ((0, 0),) * 3
