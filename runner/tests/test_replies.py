"""The checks on reply.json, the options of a question above all, on real files."""

import base64
import json
import tempfile
import unittest
from pathlib import Path

from ..conversations import MAX_IMAGE_BYTES, TurnFailed, checked_reply
from .harness import QUESTION

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 60
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 60
WEBP = b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 60


def image(media_type: str, picture: bytes) -> dict[str, str]:
    """An option's image as a factory writes it."""
    return {"media_type": media_type, "data": base64.b64encode(picture).decode()}


def broken(rule: str) -> str:
    """The turn's error for a reply that breaks this rule of the contract."""
    return f"reply.json breaks the contract: {rule}"


WARM = image("image/jpeg", JPEG)
OPTIONS: list[dict[str, object]] = [
    {"label": "Warm and handmade", "description": "Calm and homely.", "image": WARM},
    {"label": "Clean and modern", "image": image("image/png", PNG)},
    {"label": "Bold", "description": "", "image": image("image/webp", WEBP)},
    {"label": "Plain"},
]


class ReplyTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "reply.json"

    def checked(self, reply: object, finish: bool = False) -> dict[str, object]:
        self.path.write_text(json.dumps(reply))
        return checked_reply(self.path, finish)

    def assert_fails(self, reply: object, error: str) -> None:
        with self.assertRaises(TurnFailed) as failure:
            self.checked(reply)
        self.assertEqual(str(failure.exception), error)

    def test_reply_without_options_is_kept_as_before(self):
        self.assertEqual(self.checked(QUESTION), QUESTION)
        self.assertEqual(self.checked({**QUESTION, "options": []}), QUESTION)
        self.assertEqual(self.checked({**QUESTION, "options": None}), QUESTION)

    def test_options_pass_through_without_their_extra_fields(self):
        sent = [
            {**OPTIONS[0], "url": "https://example.com", "image": {**WARM, "alt": "a shop"}},
            *OPTIONS[1:],
        ]
        self.assertEqual(self.checked({**QUESTION, "options": sent}), {**QUESTION, "options": OPTIONS})

    def test_options_of_a_proposal_are_dropped(self):
        proposal = {"version": 1, "kind": "proposal", "text": "Here it is", "specification": "# Bakery\n"}
        self.assertEqual(self.checked({**proposal, "options": OPTIONS}), proposal)

    def test_largest_options_pass(self):
        largest = [
            {
                "label": f"{index}".ljust(80, "x"),
                "description": "d" * 300,
                "image": image("image/jpeg", JPEG.ljust(MAX_IMAGE_BYTES, b"\0")),
            }
            for index in range(6)
        ]
        self.assertEqual(self.checked({**QUESTION, "options": largest})["options"], largest)

    def test_broken_options_fail_the_turn(self):
        label = {"label": "Plain"}
        cases: dict[str, tuple[object, str]] = {
            "not a list": ({"label": "Plain"}, broken("options must be a list of at most 6")),
            "seven options": (
                [{"label": str(index)} for index in range(7)],
                broken("options must be a list of at most 6"),
            ),
            "not an object": (["Plain"], broken("every option must be an object")),
            "no label": ([{"description": "Calm"}], broken("every option needs a label of at most 80 characters")),
            "blank label": ([{"label": " \n"}], broken("every option needs a label of at most 80 characters")),
            "long label": ([{"label": "x" * 81}], broken("every option needs a label of at most 80 characters")),
            "label not text": ([{"label": 1}], broken("every option needs a label of at most 80 characters")),
            "equal labels": ([label, label], broken("option labels must be unique")),
            "long description": (
                [{**label, "description": "d" * 301}],
                broken("an option's description must be text of at most 300 characters"),
            ),
            "description not text": (
                [{**label, "description": ["d"]}],
                broken("an option's description must be text of at most 300 characters"),
            ),
            "image not an object": ([{**label, "image": "x"}], broken("an option's image must be a JPEG, PNG or WebP")),
            "svg": (
                [{**label, "image": image("image/svg+xml", b"<svg/>")}],
                broken("an option's image must be a JPEG, PNG or WebP"),
            ),
            "no media type": (
                [{**label, "image": {"data": image("image/png", PNG)["data"]}}],
                broken("an option's image must be a JPEG, PNG or WebP"),
            ),
            "no data": (
                [{**label, "image": {"media_type": "image/png"}}],
                broken("an option's image data must be valid base64"),
            ),
            "not base64": (
                [{**label, "image": {"media_type": "image/png", "data": "iVBO!"}}],
                broken("an option's image data must be valid base64"),
            ),
            "base64 with a line break": (
                [{**label, "image": {"media_type": "image/png", "data": "iVBORw0K\nGgo="}}],
                broken("an option's image data must be valid base64"),
            ),
            "base64 without padding": (
                [{**label, "image": {"media_type": "image/png", "data": "iVBORw0KGgo"}}],
                broken("an option's image data must be valid base64"),
            ),
            "url-safe base64": (
                [{**label, "image": {"media_type": "image/jpeg", "data": "_9j_"}}],
                broken("an option's image data must be valid base64"),
            ),
            "empty image": (
                [{**label, "image": {"media_type": "image/png", "data": ""}}],
                broken("an option's image must be 1 byte to 512 KiB"),
            ),
            "image over 512 KiB": (
                [{**label, "image": image("image/jpeg", JPEG.ljust(MAX_IMAGE_BYTES + 1, b"\0"))}],
                broken("an option's image must be 1 byte to 512 KiB"),
            ),
            "png sent as jpeg": (
                [{**label, "image": image("image/jpeg", PNG)}],
                broken("an option's image is not of its media_type"),
            ),
            "riff that is not webp": (
                [{**label, "image": image("image/webp", b"RIFF\0\0\0\0WAVEfmt ")}],
                broken("an option's image is not of its media_type"),
            ),
        }
        for name, (options, error) in cases.items():
            with self.subTest(name):
                self.assert_fails({**QUESTION, "options": options}, error)

    def test_error_never_echoes_the_factory_text(self):
        with self.assertRaises(TurnFailed) as failure:
            self.checked({**QUESTION, "options": [{"label": "secret " * 20}]})
        self.assertNotIn("secret", str(failure.exception))

    def test_reply_over_8_mib_fails_before_it_is_read(self):
        self.path.write_bytes(b" " * (8 * 1024 * 1024 + 1))
        with self.assertRaises(TurnFailed) as failure:
            checked_reply(self.path, False)
        self.assertEqual(str(failure.exception), "reply.json is larger than 8 MiB")
