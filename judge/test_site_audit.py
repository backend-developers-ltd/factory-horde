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
