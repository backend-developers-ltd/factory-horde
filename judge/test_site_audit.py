"""The fixed website audit in a real judge image: identical repeat captures and the fixtures' planted defects."""

import json
import os
from pathlib import Path

import pytest

from .visual_repeatability import capture, digests

IMAGE = os.environ.get("FH_RUNNER_BROWSER_IMAGE", "")
pytestmark = pytest.mark.skipif(
    os.environ.get("FH_RUNNER_IMAGE_TEST") != "1" or not IMAGE,
    reason="Set FH_RUNNER_IMAGE_TEST=1 and FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium",
)
VISUAL = Path(__file__).resolve().parents[1] / "localnet/fixtures/behavioral/visual"


@pytest.mark.parametrize(
    ("fixture", "defects", "present"),
    [("polished", [], True), ("mediocre", ["contrast"], True), ("broken", ["assets", "overflow", "overlap"], False)],
)
def test_audit_repeats_exactly_and_finds_the_planted_defects(
    tmp_path: Path, fixture: str, defects: list[str], present: bool
) -> None:
    first = capture(IMAGE, VISUAL / fixture, tmp_path / "first")
    second = capture(IMAGE, VISUAL / fixture, tmp_path / "second")
    assert first == second
    assert digests(tmp_path / "first") == digests(tmp_path / "second")
    assert sorted(digests(tmp_path / "first")) == ["desktop-second.png", "desktop-top.png", "mobile-top.png"]
    assert first["routine"] == "visual-v1" and first["rendered"] is True
    assert first["defects"] == defects
    imagery = first["imagery"]
    assert isinstance(imagery, dict) and imagery["present"] is present
    assert len(json.dumps(first)) <= 16384 and "127.0.0.1" not in json.dumps(first)


def test_project_without_index_is_no_site(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("No site here\n")
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["site"] is None and summary["rendered"] is False and digests(tmp_path / "out") == {}


BENIGN = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Benign</title><style>
body { font: 16px/1.5 sans-serif; margin: 24px; color: #222; background: #fff; }
.bar { position: fixed; left: 0; right: 0; bottom: 0; padding: 16px; background: #223; color: #fff; }
.slides { position: relative; height: 60px; overflow: hidden; }
.slides p { position: absolute; top: 0; left: 0; margin: 0; }
.slides p + p { opacity: 0; }
.slides p + p + p { opacity: 1; top: 80px; }
dt { display: inline; font-weight: bold; } dd { display: inline; margin: 0; }
footer { width: 260px; }
.card { position: relative; width: 300px; height: 60px; }
.card p { position: absolute; top: 0; left: 0; margin: 0; }
.card div { position: absolute; inset: 0; background: #ccd; }
.fold { height: 0; overflow: hidden; margin-bottom: -20px; }
</style></head><body>
<h1>Benign layering</h1>
<dl><dt>Popular.</dt> <dd>A definition that runs on for long enough to wrap onto several lines at a phone width,
so that its box starts where the term stands.</dd></dl>
<div class="slides"><p>First slide of a carousel</p><p>Second slide, faded out</p><p>Third slide, clipped away</p></div>
<p class="fold">A collapsed panel with its text folded away</p>
<p>Body text that continues below the fold. <span>More text.</span></p>
<div class="card"><p>Text that a cover hides</p><p>until the card is opened</p><div></div></div>
<footer><a href="#a">A footer link with a long name that wraps</a> <a href="#b">Annual report</a></footer>
<div class="bar">A consent banner that floats over the page content at the bottom of the screen.</div>
</body></html>
"""


def test_benign_layering_is_not_overlapping_text(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text(BENIGN)
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["overlaps"] == {"1280": 0, "390": 0} and summary["defects"] == []
