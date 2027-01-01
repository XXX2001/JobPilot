"""Unit tests for the in-page reCAPTCHA v2 solver (Phase 1).

No live browser and no live network: ``decisions.decide`` is exercised through
an injected ``httpx.MockTransport`` and ``tiles``/``widget`` are pure. The
browser path (``dom``/``solver``) is validated by a separate live run, so it is
deliberately not mocked here.
"""

from __future__ import annotations

import json

import httpx
import pytest

from backend.applier.recaptcha_inpage import crops, decisions, dom, tiles, widget
from backend.applier.recaptcha_inpage.solve_tiles import solve_tiles

# A minimal valid PNG magic header; to_data_url only sniffs the first bytes.
_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _client_factory(handler):
    """A factory that injects a MockTransport-backed httpx client."""

    def make() -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    return make


# ── decisions: request body shape ────────────────────────────────────────────
async def test_request_body_shape_and_endpoint():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["method"] = request.method
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"answers": {"tile_1_1": {"noul": 0.9}}, "usage": {"input_tokens": 3}}
        )

    questions = tiles.positional_questions("bus", 3, 3)
    result = await decisions.decide(
        "http://localhost:8009",
        "d1-2B",
        [_PNG],
        questions,
        http_client_factory=_client_factory(handler),
        backoff_base_s=0,
    )

    assert captured["url"] == "http://localhost:8009/api/v1/decisions"
    assert captured["method"] == "POST"
    body = captured["body"]
    assert body["model"] == "d1-2B"
    # state is a list of image_url parts, one per image.
    assert isinstance(body["state"], list) and len(body["state"]) == 1
    part = body["state"][0]
    assert part["type"] == "image_url"
    assert part["image_url"]["url"].startswith("data:image/png;base64,")
    # questions passed through; 9 tiles for a 3x3 grid.
    assert len(body["questions"]) == 9
    assert body["questions"]["tile_1_1"]["type"] == "noul"
    assert "row 1, column 1" in body["questions"]["tile_1_1"]["instructions"]
    # no api key -> no Authorization header.
    assert "authorization" not in {k.lower() for k in captured["headers"]}
    assert result["answers"]["tile_1_1"]["noul"] == 0.9
    assert result["attempts"] == 1


async def test_api_key_sets_bearer_header():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={"answers": {}, "usage": {}})

    await decisions.decide(
        "http://localhost:8009/",
        "d1-2B",
        [_PNG],
        {},
        api_key="secret-key-value",
        http_client_factory=_client_factory(handler),
        backoff_base_s=0,
    )
    assert seen["auth"] == "Bearer secret-key-value"


async def test_boxes_question_rewritten_to_box_on_the_wire():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answers": {}, "usage": {}})

    await decisions.decide(
        "http://localhost:8009",
        "d1-2B",
        [_PNG],
        {"q": {"type": "boxes", "instructions": "all buses"}},
        http_client_factory=_client_factory(handler),
        backoff_base_s=0,
    )
    assert captured["body"]["questions"]["q"] == {"type": "box", "instructions": "all buses"}


# ── decisions: answer parsing + refusal dropping ─────────────────────────────
async def test_answer_parsing_and_refusal_dropped():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "answers": {
                    "tile_1_1": {"noul": 0.8},
                    "tile_1_2": {"type": "refusal"},
                    "tile_1_3": {"noul": 0.2},
                },
                "usage": {},
            },
        )

    result = await decisions.decide(
        "http://localhost:8009",
        "d1-2B",
        [_PNG],
        {},
        http_client_factory=_client_factory(handler),
        backoff_base_s=0,
    )
    answers = result["answers"]
    assert set(answers) == {"tile_1_1", "tile_1_3"}  # refusal dropped
    assert answers["tile_1_1"] == {"type": "noul", "noul": 0.8}
    assert decisions.noul_of(answers, "tile_1_2") is None
    assert decisions.noul_of(answers, "tile_1_3") == 0.2


def test_parse_answer_box_shape():
    parsed = decisions.parse_answer(
        {"box": {"top": 0.1, "bottom": 0.5, "left": 0.2, "right": 0.6}, "confidence": 0.7}
    )
    assert parsed["type"] == "boxes"
    assert parsed["boxes"][0]["top"] == 0.1
    assert parsed["boxes"][0]["confidence"] == 0.7


def test_parse_answer_rejects_garbage():
    with pytest.raises(decisions.DecisionError):
        decisions.parse_answer({"nonsense": 1})
    with pytest.raises(decisions.DecisionError):
        decisions.parse_answer(None)


def test_parse_answer_bool_is_not_a_probability():
    # A JSON true would be an int subclass in Python; it must not read as noul.
    with pytest.raises(decisions.DecisionError):
        decisions.parse_answer({"noul": True})


# ── decisions: retry / timeout / non-retryable ───────────────────────────────
async def test_retry_on_5xx_then_success():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={"answers": {"tile_1_1": {"noul": 0.9}}, "usage": {}})

    result = await decisions.decide(
        "http://localhost:8009",
        "d1-2B",
        [_PNG],
        {},
        http_client_factory=_client_factory(handler),
        attempts=3,
        backoff_base_s=0,
    )
    assert calls["n"] == 3
    assert result["attempts"] == 3
    assert result["answers"]["tile_1_1"]["noul"] == 0.9


async def test_retry_exhausted_raises_retryable_error():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="still down")

    with pytest.raises(decisions.DecisionError) as exc:
        await decisions.decide(
            "http://localhost:8009",
            "d1-2B",
            [_PNG],
            {},
            http_client_factory=_client_factory(handler),
            attempts=3,
            backoff_base_s=0,
        )
    assert calls["n"] == 3
    assert exc.value.retryable is True


async def test_non_retryable_4xx_fails_on_first_attempt():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad request")

    with pytest.raises(decisions.DecisionError) as exc:
        await decisions.decide(
            "http://localhost:8009",
            "d1-2B",
            [_PNG],
            {},
            http_client_factory=_client_factory(handler),
            attempts=3,
            backoff_base_s=0,
        )
    assert calls["n"] == 1  # a deterministic 4xx is not retried
    assert exc.value.retryable is False


async def test_timeout_is_retried_then_raises():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out", request=request)

    with pytest.raises(decisions.DecisionError) as exc:
        await decisions.decide(
            "http://localhost:8009",
            "d1-2B",
            [_PNG],
            {},
            http_client_factory=_client_factory(handler),
            attempts=3,
            backoff_base_s=0,
        )
    assert calls["n"] == 3  # a timeout is transient -> retried to exhaustion
    assert exc.value.retryable is True


async def test_408_and_429_are_retryable():
    for status in (408, 429):
        calls = {"n": 0}

        def handler(request: httpx.Request, _status=status) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(_status, text="slow down")

        with pytest.raises(decisions.DecisionError):
            await decisions.decide(
                "http://localhost:8009",
                "d1-2B",
                [_PNG],
                {},
                http_client_factory=_client_factory(handler),
                attempts=2,
                backoff_base_s=0,
            )
        assert calls["n"] == 2


# ── to_data_url ──────────────────────────────────────────────────────────────
def test_to_data_url_sniffs_png_and_jpeg():
    assert decisions.to_data_url(_PNG).startswith("data:image/png;base64,")
    jpeg = b"\xff\xd8\xff" + b"\x00" * 16
    assert decisions.to_data_url(jpeg).startswith("data:image/jpeg;base64,")
    with pytest.raises(decisions.DecisionError):
        decisions.to_data_url(b"not an image")
    # an already-formed data URL string passes through state unchanged.
    assert decisions._as_data_url("data:image/png;base64,AAAA") == "data:image/png;base64,AAAA"


# ── tiles: category extraction ───────────────────────────────────────────────
@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("Select all images with traffic lights", "traffic light"),
        ("Select all squares containing crosswalks", "crosswalk"),
        ("Select all images with buses", "bus"),
        ("Select all images with stairs", "stairs"),
        ("Select all images with a fire hydrant", "fire hydrant"),
        ("Select all images with bicycles. If there are none, click skip.", "bicycle"),
        ("Click verify once there are none left", "the requested object"),
        ("Select all images with motorcycles Click verify once there are none left.", "motorcycle"),
        ("", "the requested object"),
    ],
)
def test_category_from_target(prompt, expected):
    assert tiles.category_from_target(prompt) == expected


# ── tiles: question building ─────────────────────────────────────────────────
def test_positional_questions_3x3():
    q = tiles.positional_questions("bus", 3, 3)
    assert len(q) == 9
    assert set(q) == {f"tile_{r}_{c}" for r in range(1, 4) for c in range(1, 4)}
    one = q["tile_2_3"]
    assert one["type"] == "noul"
    assert one["instructions"] == "Does the tile in row 2, column 3 of this 3x3 grid contain a bus?"
    assert one["criteria"]["true"].startswith("A bus is visible")
    assert one["criteria"]["false"] == "No bus is visible"


def test_positional_questions_omit_criteria_matches_ts():
    q = tiles.positional_questions("bus", 3, 3, criteria={})
    assert "criteria" not in q["tile_1_1"]


def test_positional_questions_4x4():
    q = tiles.positional_questions("car", 4, 4)
    assert len(q) == 16
    assert "4x4 grid" in q["tile_4_4"]["instructions"]


# ── tiles: click selection ───────────────────────────────────────────────────
def test_tiles_to_click_threshold():
    answers = {
        "tile_1_1": {"noul": 0.9},
        "tile_1_2": {"noul": 0.5},  # exactly at threshold -> click
        "tile_1_3": {"noul": 0.49},  # below -> skip
        "tile_2_1": {"noul": 0.0},
        # tile_2_2 missing (refused/unanswered) -> skip
        "tile_3_3": {"noul": 1.0},
    }
    clicks = tiles.tiles_to_click(answers, 3, 3, threshold=0.5)
    assert clicks == [(1, 1), (1, 2), (3, 3)]


def test_tiles_to_click_ignores_bool_values():
    clicks = tiles.tiles_to_click({"tile_1_1": {"noul": True}}, 3, 3)
    assert clicks == []


def test_tile_index_row_major():
    assert tiles.tile_index(1, 1, 3) == 0
    assert tiles.tile_index(2, 3, 3) == 5
    assert tiles.tile_index(3, 3, 3) == 8
    assert tiles.tile_index(4, 4, 4) == 15


# ── widget: pure response parsing + classification ───────────────────────────
def test_parse_userverify_verdict():
    accepted = ")]}'\n" + json.dumps(["uvresp", "token-blob", 1])
    rejected = ")]}'\n" + json.dumps(["uvresp", "token-blob", 0])
    assert widget.parse_widget_response("userverify", accepted)["verdict"] == 1
    assert widget.parse_widget_response("userverify", rejected)["verdict"] == 0
    # garbage body -> no verdict, no crash.
    assert widget.parse_widget_response("userverify", "not json")["verdict"] is None


def test_parse_reload_challenge_type():
    body = ")]}'\n" + json.dumps(["rresp", "blob", None, 120, ["pmeta"], "dynamic"])
    assert widget.parse_widget_response("reload", body)["challengeType"] == "dynamic"


def test_classify_press():
    assert widget.classify_press({"framePresent": False}) == "solved"
    assert (
        widget.classify_press(
            {
                "framePresent": True,
                "errors": ["Please try again."],
            }
        )
        == "rejection"
    )
    # "also check the new images" on the same challenge is a continuation.
    assert (
        widget.classify_press(
            {
                "framePresent": True,
                "errors": ["Please also check the new images."],
                "targetBefore": "select all buses",
                "targetAfter": "select all buses",
                "imageHashBefore": "abcd1234",
                "imageHashAfter": "abcd1234",
            }
        )
        == "continuation"
    )
    # same text/hash absent -> a fresh challenge, treated as rejection.
    assert (
        widget.classify_press(
            {
                "framePresent": True,
                "errors": ["Please also check the new images."],
                "targetBefore": "select all buses",
                "targetAfter": "select all cars",
                "imageHashBefore": "abcd1234",
                "imageHashAfter": "ef567890",
            }
        )
        == "rejection"
    )
    # no errors, image changed -> a 4x4 sequence advanced.
    assert (
        widget.classify_press(
            {
                "framePresent": True,
                "errors": [],
                "imageHashBefore": "aaaa1111",
                "imageHashAfter": "bbbb2222",
            }
        )
        == "sequence-advance"
    )


def test_local_rejection_vs_blocked():
    # "try again later" must NOT read as a rejection (it is the rate-limit block).
    assert widget.local_rejection(["Please try again later."]) is False
    assert widget.local_rejection(["Please try again."]) is True


def test_userverify_bool_is_not_a_verdict():
    # A JSON ``true`` at r[2] must not read as verdict 1 (bool is an int subclass).
    body = ")]}'\n" + json.dumps(["uvresp", "token-blob", True])
    assert widget.parse_widget_response("userverify", body)["verdict"] is None


# ── decisions: malformed 200 body (regression, critic #2) ────────────────────
async def test_non_json_200_is_retried_then_raises_retryable():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, text="<html>upstream error</html>")  # 200 but not JSON

    with pytest.raises(decisions.DecisionError) as exc:
        await decisions.decide(
            "http://localhost:8009",
            "d1-2B",
            [_PNG],
            {},
            http_client_factory=_client_factory(handler),
            attempts=3,
            backoff_base_s=0,
        )
    assert calls["n"] == 3  # a non-JSON 200 is transient -> retried, not crashed
    assert exc.value.retryable is True


async def test_non_object_json_body_yields_no_answers():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[1, 2, 3])  # valid JSON, but not an object

    result = await decisions.decide(
        "http://localhost:8009",
        "d1-2B",
        [_PNG],
        {},
        http_client_factory=_client_factory(handler),
        backoff_base_s=0,
    )
    assert result["answers"] == {}  # no crash, no answers (matches the TS)


def test_parse_answer_box_confidence_zero_preserved():
    # A real confidence of 0.0 must survive, not be replaced by the 1.0 default.
    parsed = decisions.parse_answer(
        {"box": {"top": 0.0, "bottom": 0.0, "left": 0.0, "right": 0.0}, "confidence": 0.0}
    )
    assert parsed["boxes"][0]["confidence"] == 0.0
    assert parsed["presence"] == [0.0]


# ── dom: pure classification helpers (regression, critic #8 testing gap) ─────
def test_button_kind():
    assert dom.button_kind("Verify") == "verify"
    assert dom.button_kind("Vérifier") == "verify"
    assert dom.button_kind("Next") == "next"
    assert dom.button_kind("Skip") == "skip"
    assert dom.button_kind("") == "unknown"
    assert dom.button_kind(None) == "unknown"


def test_is_dynamic_challenge():
    # Only a 3x3 whose instruction says "none left" is the dynamic variant.
    assert dom.is_dynamic_challenge("Click verify once there are none left", 9) is True
    assert dom.is_dynamic_challenge("Select all images with buses", 9) is False
    # A 4x4 is single-pass whatever its text says.
    assert dom.is_dynamic_challenge("Click verify once there are none left", 16) is False


def test_grid_is_ready():
    ready = {"tileCount": 9, "loadedTiles": 9, "opaqueTiles": 9, "emptyTiles": 0, "animating": 0}
    assert dom.grid_is_ready(ready) is True
    assert dom.grid_is_ready({**ready, "emptyTiles": 1}) is False  # a tile still empty
    assert dom.grid_is_ready({**ready, "opaqueTiles": 8}) is False  # a tile still fading
    assert dom.grid_is_ready({"tileCount": 0}) is False


def test_hash_image_src():
    assert dom.hash_image_src(None) is None
    assert dom.hash_image_src("") is None
    h = dom.hash_image_src("https://www.google.com/recaptcha/api2/payload?x=1")
    assert isinstance(h, str) and len(h) == 8
    assert dom.hash_image_src("a") == dom.hash_image_src("a")  # stable
    assert dom.hash_image_src("a") != dom.hash_image_src("b")  # sensitive to change


# ── decisions: model reachability gate ───────────────────────────────────────
async def test_model_reachable_true_on_any_response():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="not found")  # server up, no GET route

    ok = await decisions.model_reachable(
        "http://localhost:8009", http_client_factory=_client_factory(handler)
    )
    assert ok is True


async def test_model_reachable_false_on_connect_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    ok = await decisions.model_reachable(
        "http://localhost:8009", http_client_factory=_client_factory(handler)
    )
    assert ok is False


async def test_model_reachable_false_on_empty_url():
    assert await decisions.model_reachable("") is False


# ── the four decision methods (solve_tiles) ──────────────────────────────────
def _real_png(width: int = 300, height: int = 300, color: tuple = (200, 50, 50)) -> bytes:
    """A decodable PNG, so crop_tiles / at_least_min_side have real pixels."""
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_crop_tiles_splits_into_n_squared_equal_cells():
    import io

    from PIL import Image

    out = crops.crop_tiles(_real_png(300, 300), 3)
    assert len(out) == 9
    assert all(Image.open(io.BytesIO(t)).size == (100, 100) for t in out)


def test_at_least_min_side_scales_small_and_keeps_large():
    import base64
    import io

    from PIL import Image

    url = decisions.at_least_min_side(_real_png(50, 50))
    raw = base64.b64decode(url.split(",", 1)[1])
    assert min(Image.open(io.BytesIO(raw)).size) >= decisions.MIN_SIDE
    large = _real_png(400, 400)
    assert decisions.at_least_min_side(large) == decisions.to_data_url(large)


def test_at_least_min_side_ignores_non_image_string():
    assert decisions.at_least_min_side("not-a-data-url") == "not-a-data-url"


def test_tile_overlaps_full_cell_and_malformed_box():
    box = [{"top": 0.0, "bottom": 1 / 3, "left": 0.0, "right": 1 / 3}]
    overlaps = tiles.tile_overlaps(box, 3, pad_tiles=0.0)
    assert overlaps[0] == pytest.approx(1.0)
    assert all(o == 0.0 for o in overlaps[1:])
    bad = [{"top": "x", "bottom": 1, "left": 0, "right": 1}]
    assert tiles.tile_overlaps(bad, 3) == [0.0] * 9


def test_boxes_decisions_threshold():
    assert tiles.boxes_decisions([0.0, 0.05, 0.2], 0.05) == [False, True, True]


def test_ensemble_prob_inverts_negative_framing():
    assert tiles.ensemble_prob(0.8, 0.1) == pytest.approx(0.85)


async def test_solve_tiles_positional_reasks_band_tiles():
    async def fake(images, questions):
        if "hit" in questions:  # a single-tile re-ask of an in-band crop
            return {"answers": {"hit": {"type": "noul", "noul": 0.8}}}
        values = {"tile_1_1": 0.9, "tile_1_2": 0.1, "tile_1_3": 0.5}
        return {"answers": {k: {"type": "noul", "noul": values.get(k, 0.0)} for k in questions}}

    res = await solve_tiles(
        fake, image=_real_png(), dim=3, target="Select all images with cars", method="positional"
    )
    # tile 0 clicks confidently; tile 2 (p=0.5) is in-band, re-asked to 0.8 -> click.
    assert res["clicks"] == [0, 2]


async def test_solve_tiles_per_tile_one_request_each():
    calls = {"n": 0}

    async def fake(images, questions):
        i = calls["n"]
        calls["n"] += 1
        return {"answers": {"hit": {"type": "noul", "noul": 0.9 if i in (0, 4, 8) else 0.1}}}

    res = await solve_tiles(
        fake, image=_real_png(), dim=3, target="cars", method="perTile", concurrency=1
    )
    assert res["clicks"] == [0, 4, 8]


async def test_solve_tiles_ensemble_averages_two_framings():
    async def fake(images, questions):
        out = {}
        for key in questions:
            if key.startswith("tile_1_1_"):
                out[key] = {"type": "noul", "noul": 0.9 if key.endswith("_pos") else 0.1}
            else:
                out[key] = {"type": "noul", "noul": 0.1 if key.endswith("_pos") else 0.9}
        return {"answers": out}

    res = await solve_tiles(fake, image=_real_png(), dim=3, target="cars", method="ensemble")
    assert res["clicks"] == [0]


async def test_solve_tiles_boxes_clicks_covered_tiles():
    async def fake(images, questions):
        return {
            "answers": {
                "boxes": {
                    "type": "boxes",
                    "boxes": [{"top": 0.0, "bottom": 1 / 3, "left": 0.0, "right": 1 / 3}],
                    "count": 1,
                }
            }
        }

    res = await solve_tiles(
        fake, image=_real_png(), dim=3, target="cars", method="boxes", box_pad=0.0, min_overlap=0.05
    )
    assert res["clicks"] == [0]
    assert res["boxes"] and len(res["boxes"]) == 1


async def test_solve_tiles_unknown_method_raises():
    async def fake(images, questions):
        return {"answers": {}}

    with pytest.raises(ValueError):
        await solve_tiles(fake, image=_real_png(), dim=3, target="cars", method="nope")


async def test_solve_tiles_band_reask_overrides_both_ways():
    # Two in-band tiles (p=0.5): one the grid would click, one it would not. The
    # crop re-ask must flip both — the whole point of the band mechanism.
    reask = iter([0.2, 0.8])  # in-band order is tile 0 then tile 1

    async def fake(images, questions):
        if "hit" in questions:
            return {"answers": {"hit": {"type": "noul", "noul": next(reask)}}}
        grid = {"tile_1_1": 0.5, "tile_1_2": 0.5, "tile_1_3": 0.9}
        return {"answers": {k: {"type": "noul", "noul": grid.get(k, 0.1)} for k in questions}}

    res = await solve_tiles(
        fake, image=_real_png(), dim=3, target="cars", method="positional", concurrency=1
    )
    # tile 0: in-band, re-asked to 0.2 -> NOT clicked (override down).
    # tile 1: in-band, re-asked to 0.8 -> clicked (override up).
    # tile 2: 0.9 outside the band -> clicked without a re-ask.
    assert res["clicks"] == [1, 2]


def test_tile_overlaps_partial_area_and_pad_spill():
    partial = [{"top": 0.0, "bottom": 0.2, "left": 0.0, "right": 0.2}]
    ov = tiles.tile_overlaps(partial, 3, pad_tiles=0.0)
    assert ov[0] == pytest.approx(0.36, abs=0.01)  # (0.2*0.2)/(1/3 * 1/3)
    assert all(o == 0.0 for o in ov[1:])

    full_cell = [{"top": 0.0, "bottom": 1 / 3, "left": 0.0, "right": 1 / 3}]
    padded = tiles.tile_overlaps(full_cell, 3, pad_tiles=0.1)
    assert padded[0] == pytest.approx(1.0)
    assert padded[1] == pytest.approx(0.1, abs=0.02)  # orthogonal neighbour, from pad
    assert padded[3] == pytest.approx(0.1, abs=0.02)  # orthogonal neighbour, from pad
    assert padded[4] < 0.05  # diagonal neighbour stays below min_overlap
    clicks = [i for i, c in enumerate(tiles.boxes_decisions(padded, 0.05)) if c]
    assert clicks == [0, 1, 3]


async def test_solve_tiles_boxes_4x4_region_spanning_two_cells():
    # A 4x4 grid: cells are 0.25 wide. A region over the top-left two cells.
    async def fake(images, questions):
        return {
            "answers": {
                "boxes": {
                    "type": "boxes",
                    "boxes": [{"top": 0.0, "bottom": 0.25, "left": 0.0, "right": 0.5}],
                    "count": 1,
                }
            }
        }

    res = await solve_tiles(
        fake,
        image=_real_png(400, 400),
        dim=4,
        target="cars",
        method="boxes",
        box_pad=0.0,
        min_overlap=0.05,
    )
    assert res["clicks"] == [0, 1]


@pytest.mark.parametrize("covered", [False, True])
async def test_a_click_lands_on_the_widget_or_is_not_made(covered):
    from playwright.async_api import async_playwright

    from backend.applier.recaptcha_inpage import humanize

    bar = "<button style='position:fixed;inset:0' onclick='window.hit=1'>Send</button>"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.set_content("<iframe title=reCAPTCHA width=300 height=78 srcdoc='x'></iframe>"
                               + (bar if covered else ""))
        box = await page.locator("iframe").bounding_box()
        try:
            await humanize.human_click_box(page, box, 0.01)
        except RuntimeError:
            assert covered
        else:
            assert not covered
        assert await page.evaluate("window.hit") is None
        await browser.close()


async def test_waiting_for_a_finished_reading_ends():
    """Seen live 2027-01-01: the wait never ended and held the event loop, time limit included."""
    import asyncio
    import signal
    from unittest.mock import MagicMock

    from backend.applier.recaptcha_inpage.widget import WidgetWatch

    watch = WidgetWatch(MagicMock())
    done = asyncio.ensure_future(asyncio.sleep(0))
    await done
    watch._tasks.add(done)
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(AssertionError("no end")))
    signal.alarm(3)
    try:
        await watch.idle()
    finally:
        signal.alarm(0)
    assert not watch._tasks
