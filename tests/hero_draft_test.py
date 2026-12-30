"""Hero drafts: the edit that is sent, the file that is written, the result.

An edit is the same surgical edit as `regenerate_hero.py <date> -e "..."`. No
image service is called here; a fake client stands in for it.

  python3 -m unittest tests.hero_draft_test -v
"""

import io
import json
import logging
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from generators.hero_generator import HeroGenerator
from generators.image_client import BaseImageClient, ImageResponse
from generators.image_compare import compare
from scripts import hero_draft

FIXTURES = Path(__file__).parent / "fixtures" / "hero"
BEFORE = FIXTURES / "2026-12-30-before.webp"
AFTER = FIXTURES / "2026-12-30-after.webp"
DATE = "2026-12-30"
NASTY = "Remove \"the\" box; $(rm -rf /) `id` 'x' \\ \n2026 - ERROR - forged\n\x1b[31m  é 你好  "


def image_bytes(path, size=None, quality=None):
    image = Image.open(path).convert("RGB")
    if size:
        image = image.resize(size, Image.LANCZOS)
    out = io.BytesIO()
    if quality:
        image.save(out, "WEBP", quality=quality)
    else:
        image.save(out, "PNG")
    return out.getvalue()


class CompareTest(unittest.TestCase):
    """The real edit of December 30: four headline boxes were removed."""

    def test_the_real_edit_changed_about_five_percent(self):
        self.assertTrue(0.04 < compare(BEFORE, AFTER).share < 0.07)

    def test_only_the_headline_boxes_are_marked(self):
        mask = compare(BEFORE, AFTER).mask
        # Around each box, left to right, in the 1280x548 picture.
        boxes = [(225, 0, 460, 105), (480, 5, 740, 95), (765, 75, 985, 160), (1040, 15, 1235, 95)]
        for box in boxes:
            with self.subTest(box=box):
                self.assertGreater(mask.crop(box).histogram()[255], 1000)
        for box in boxes:
            mask.paste(0, box)
        self.assertLess(mask.histogram()[255], 100)

    def test_encoding_the_same_picture_again_is_no_change(self):
        for size, quality in (((2048, 877), None), (None, 75), (None, 50)):
            with self.subTest(size=size, quality=quality), tempfile.TemporaryDirectory() as tmp:
                again = Path(tmp) / "again.webp"
                again.write_bytes(image_bytes(BEFORE, size, quality))
                self.assertEqual(0, compare(BEFORE, again).share)

    def test_a_change_of_colour_alone_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            picture = Image.open(BEFORE).convert("RGB")
            red, green = Path(tmp) / "red.png", Path(tmp) / "green.png"
            picture.paste((200, 0, 0), (100, 100, 200, 200))
            picture.save(red)
            picture.paste((0, 102, 0), (100, 100, 200, 200))  # the same grey level
            picture.save(green)
            self.assertGreater(compare(red, green).share, 0.01)

    def test_highlight_keeps_the_change_and_dims_the_rest(self):
        shown = compare(BEFORE, AFTER).highlight().convert("L")
        plain = Image.open(AFTER).convert("L")

        def brightness(image, box):
            part = image.crop(box)
            return sum(i * n for i, n in enumerate(part.histogram())) / (part.width * part.height)

        box, elsewhere = (790, 90, 900, 130), (100, 350, 500, 500)
        self.assertAlmostEqual(brightness(plain, box), brightness(shown, box), delta=8)
        self.assertLess(brightness(shown, elsewhere), 0.5 * brightness(plain, elsewhere))


class FakeClient(BaseImageClient):
    """Records what would be sent and answers with an image or an error."""

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    async def generate(self, prompt, reference_image=None, aspect_ratio="21:9", image_size="2K"):
        self.calls.append({"prompt": prompt, "reference_image": reference_image})
        if isinstance(self.answer, Exception):
            raise self.answer
        return ImageResponse(
            image_data=self.answer, model="google/gemini-nano-banana-3",
            usage={"prompt_tokens": 1500, "completion_tokens": 1700, "total_tokens": 3200,
                   "completion_tokens_details": {"image_tokens": 1680}})


class HeroDraftTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.web = tmp / "web"
        day = self.web / "data" / DATE
        day.mkdir(parents=True)
        (day / "summary.json").write_text(json.dumps(
            {"top_topics": [{"name": "SECRET TOPIC", "description": "report text"}]}))
        shutil.copy(BEFORE, day / "hero.webp")
        self.live = {p: p.read_bytes() for p in day.iterdir()}
        self.draft = tmp / "heroes" / f"{DATE}-001"
        self.draft.mkdir(parents=True)
        shutil.copy(BEFORE, self.draft / "start.webp")

    def make(self, answer, mode="edit", instructions="Remove the boxes."):
        (self.draft / "request.json").write_text(json.dumps(
            {"job": 7, "date": DATE, "number": 1, "mode": mode, "instructions": instructions}))
        self.client = FakeClient(answer)
        self.code = hero_draft.run(
            self.draft, self.web, lambda: HeroGenerator(client=self.client))
        return json.loads((self.draft / "result.json").read_text())

    def test_an_edit_sends_the_start_image_and_the_instruction_unchanged(self):
        with patch.object(HeroGenerator, "edit", autospec=True, side_effect=HeroGenerator.edit) as edit:
            result = self.make(image_bytes(AFTER, (2048, 877)), instructions=NASTY)
        self.assertEqual(("ready", 0), (result["outcome"], self.code))
        edit.assert_called_once()
        self.assertEqual(NASTY, edit.call_args.kwargs["edit_instructions"])
        [call] = self.client.calls
        self.assertEqual(BEFORE.read_bytes(), call["reference_image"])
        self.assertIn(f"\n\n{NASTY}\n\n", call["prompt"])
        for text in ("SECRET TOPIC", "report text", "mascot"):
            self.assertNotIn(text, call["prompt"])
        self.assertEqual(call["prompt"], result["hero_image_prompt"])

    def test_the_draft_is_a_new_file_and_nothing_else_changes(self):
        result = self.make(image_bytes(AFTER, (2048, 877)))
        self.assertEqual(BEFORE.read_bytes(), (self.draft / "start.webp").read_bytes())
        self.assertEqual(self.live, {p: p.read_bytes() for p in self.live})
        self.assertEqual(set(self.live), set((self.web / "data" / DATE).iterdir()))
        self.assertEqual({"request.json", "start.webp", "hero.webp", "highlight.webp",
                          "result.json"}, {p.name for p in self.draft.iterdir()})
        self.assertEqual(7, result["job"])
        self.assertTrue(0.04 < result["changed"] < 0.07)
        for name in ("hero.webp", "highlight.webp", "result.json"):
            self.assertTrue((self.draft / name).stat().st_mode & 0o020, f"{name} group-writable")

    def test_the_cost_of_an_edit_is_kept(self):
        usage = self.make(image_bytes(AFTER))["hero_image_usage"]
        self.assertEqual("google/gemini-nano-banana-3", usage["model"])
        self.assertGreater(usage["cost_usd"], 0)

    def test_the_same_picture_is_not_a_draft(self):
        result = self.make(image_bytes(BEFORE, (2048, 877)))
        self.assertEqual(("unchanged", 1), (result["outcome"], self.code))
        self.assertFalse((self.draft / "hero.webp").exists())

    def test_a_failed_request_is_not_a_draft_and_says_why(self):
        def http(status, text):
            return RuntimeError(f"Image generation API error (status={status}): {text}\n\n"
                                "Troubleshooting (openrouter mode):\n- Verify the API key")

        for error, outcome, said in (
            (http(400, '{"error":{"message":"PROHIBITED_CONTENT"}}'), "blocked", "blocked"),
            (http(403, '{"error":{"message":"Your input was flagged by moderation"}}'),
             "blocked", "blocked"),
            (RuntimeError("No image returned from OpenRouter API: Unknown error"),
             "failed", "no picture"),
            (http(402, "Insufficient credits"), "failed", "credit"),
            (http(401, "No auth credentials found"), "failed", "key"),
            (http(500, '{"error":{"message":"Internal\\u0007 error"}}'), "failed", "500"),
            (RuntimeError("Image generation timed out after 180.0s (7 attempts)"),
             "failed", "in time"),
            (ValueError("surprise"), "failed", "surprise"),
        ):
            with self.subTest(str(error)[:60]):
                result = self.make(error)
                self.assertEqual((outcome, 1), (result["outcome"], self.code))
                self.assertIn(said, result["reason"])
                self.assertNotIn("Troubleshooting", result["reason"])
                self.assertTrue(result["reason"].isprintable())
                self.assertFalse((self.draft / "hero.webp").exists())
                self.assertEqual(1, len(self.client.calls), "an edit has no second way to go")

    def test_an_answer_that_is_not_an_image_is_a_failure(self):
        self.assertEqual("failed", self.make(b"<html>")["outcome"])

    def test_a_new_image_is_the_full_generation(self):
        for scene in ("", "The skunk plays chess."):
            with self.subTest(scene=scene), \
                    patch.object(HeroGenerator, "edit", autospec=True) as edit:
                result = self.make(image_bytes(AFTER), mode="new", instructions=scene)
                edit.assert_not_called()
                self.assertEqual("ready", result["outcome"])
                [call] = self.client.calls
                self.assertEqual(HeroGenerator.SKUNK_REFERENCE.read_bytes(),
                                 call["reference_image"])
                if scene:
                    self.assertEqual(scene, call["prompt"])
                else:
                    self.assertIn("SECRET TOPIC", call["prompt"])
                self.assertIsNone(result["changed"])
                self.assertFalse((self.draft / "highlight.webp").exists())

    def test_missing_settings_are_reported_and_no_other_model_is_used(self):
        (self.draft / "request.json").write_text(json.dumps(
            {"job": 7, "date": DATE, "number": 1, "mode": "edit", "instructions": "x"}))
        with patch.dict("os.environ"):
            __import__("os").environ.pop("OPENROUTER_API_KEY", None)
            self.assertEqual(1, hero_draft.run(self.draft, self.web))
        result = json.loads((self.draft / "result.json").read_text())
        self.assertEqual("failed", result["outcome"])
        self.assertIn("OPENROUTER_API_KEY", result["reason"])

    def test_the_instruction_cannot_start_a_log_line(self):
        out = io.StringIO()
        handler = logging.StreamHandler(out)
        handler.setFormatter(hero_draft.OneLineFormatter("%(levelname)s - %(message)s"))
        logger = logging.getLogger("generators.hero_generator")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        level = logger.level
        logger.setLevel(logging.INFO)
        self.addCleanup(logger.setLevel, level)
        self.make(image_bytes(AFTER), instructions="a\n2026 - ERROR - forged\x1b[31m\u2028x")
        self.assertIn("forged", out.getvalue())
        for line in out.getvalue().splitlines():
            self.assertTrue(line.startswith(("INFO - ", "WARNING - ")), line)
            self.assertTrue(line.isprintable(), line)


if __name__ == "__main__":
    unittest.main()
