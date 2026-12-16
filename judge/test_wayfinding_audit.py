"""Unit and container browser tests for the wayfinding-v1 audit script."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import cast

import pytest

from . import judge, wayfinding_audit

IMAGE = os.environ.get("FH_RUNNER_BROWSER_IMAGE", "")
browser = pytest.mark.skipif(
    os.environ.get("FH_RUNNER_IMAGE_TEST") != "1" or not IMAGE,
    reason="Set FH_RUNNER_IMAGE_TEST=1 and FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium",
)

GOALS = [
    {
        "id": "headlamp-runtime",
        "goal": "Find the medium-mode runtime of the TrailPro 600.",
        "expected_fact": "14 hours",
        "topic_terms": ["TrailPro 600"],
    },
    {
        "id": "warranty-duration",
        "goal": "Check how long manufacturing defects are covered.",
        "expected_fact": "5 years",
        "topic_terms": ["warranty"],
    },
]


def capture(image: str, site: Path, out: Path, goals: list[dict[str, object]] | None = None) -> dict[str, object]:
    """Run wayfinding-audit inside a networkless application sandbox container.

    Raises:
        RuntimeError: The audit container exited non-zero.
    """
    out.mkdir(parents=True, exist_ok=True)
    script = "python3 -I /usr/local/bin/wayfinding-audit >/out/summary.json"
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-i",
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--memory",
            "2g",
            "--pids-limit",
            "512",
            "--tmpfs",
            "/tmp:rw,exec,nosuid,nodev,size=256m",
            "--env",
            "HOME=/tmp/home",
            "--env",
            "XDG_CACHE_HOME=/tmp/.cache",
            "--mount",
            f"type=bind,src={site.resolve()},dst=/submission,readonly",
            "--mount",
            f"type=bind,src={out.resolve()},dst=/out",
            "--entrypoint",
            "/bin/sh",
            image,
            "-c",
            script,
        ],
        input=json.dumps(GOALS if goals is None else goals),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"wayfinding-audit failed: {result.stderr[-2000:]}")
    return cast(dict[str, object], json.loads((out / "summary.json").read_text()))


def build_clean_site(root: Path, *, hidden_links: bool = False, extra_nav_links: int = 0) -> Path:
    """Create a small static multi-page catalog fixture."""
    root.mkdir(parents=True, exist_ok=True)
    extra = "".join(f'<li><a href="promo-{i}.html">Deal {i}</a></li>' for i in range(extra_nav_links))
    hidden = (
        '<div style="opacity:0.01;position:absolute;left:-9999px;font-size:1px;">'
        '<a href="lighting.html">Hidden TrailPro 600 shortcut 14 hours</a></div>'
        if hidden_links
        else ""
    )
    head = (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>body{font:16px sans-serif;margin:16px}nav ul{display:flex;gap:12px;list-style:none;padding:0}</style>"
        "</head><body>"
    )
    nav = (
        f"<header><nav><ul><li><a href='index.html'>Home</a></li>"
        f"<li><a href='lighting.html'>Lighting</a></li>"
        f"<li><a href='warranty.html'>Warranty</a></li>{extra}</ul></nav></header>"
    )
    (root / "index.html").write_text(
        f"{head}{nav}<main><h1>Trail Gear</h1><p>Choose a section above.</p>{hidden}</main></body></html>"
    )
    (root / "lighting.html").write_text(
        f"{head}{nav}<main><h1>Lighting</h1><a href='trailpro.html'>TrailPro 600 Headlamp</a></main></body></html>"
    )
    (root / "trailpro.html").write_text(
        f"{head}{nav}<main><h1>TrailPro 600 Headlamp</h1>"
        "<table><tr><th>Medium Runtime</th><td>14 hours</td></tr></table></main></body></html>"
    )
    (root / "warranty.html").write_text(
        f"{head}{nav}<main><h1>Warranty</h1><p>Manufacturing defects covered for 5 years.</p></main></body></html>"
    )
    for i in range(extra_nav_links):
        (root / f"promo-{i}.html").write_text(f"{head}{nav}<main><h1>Deal {i}</h1></main></body></html>")
    return root


def test_wayfinding_definition_and_scan_cost_overload() -> None:
    definition = judge.check_definition("wayfinding-v1")
    assert definition["scoring"] == "numeric"
    assert [c["name"] for c in judge.check_categories("wayfinding-v1")] == ["wayfinding-v1"]
    assert wayfinding_audit.DESKTOP == (1280, 800)
    assert wayfinding_audit.MOBILE == (390, 844)
    small = wayfinding_audit.screen_scan_cost(10)
    medium = wayfinding_audit.screen_scan_cost(20)
    mega = wayfinding_audit.screen_scan_cost(92)
    assert small < medium < mega
    assert mega > 20.0


def test_compact_summary_enforces_capture_size_bound() -> None:
    huge_candidates = [[f"Option {i} " + ("x" * 90), "Section"] for i in range(100)]
    summary: dict[str, object] = {
        "routine": "wayfinding-v1",
        "rendered": True,
        "metrics": {"reachability": 1.0, "site_health": 1.0, "click_efficiency": 0.7, "on_page_efficiency": 0.6},
        "states": {f"S{i}": {"headings": ["Heading"], "candidates": huge_candidates} for i in range(8)},
        "goal_outcomes": [],
    }
    compacted = wayfinding_audit.compact_summary(summary)
    assert len(json.dumps(compacted, sort_keys=True).encode("utf-8")) <= wayfinding_audit.SUMMARY_LIMIT


@browser
def test_wayfinding_audit_repeats_cleanly_and_ignores_hidden_links(tmp_path: Path) -> None:
    project = build_clean_site(tmp_path / "project", hidden_links=True)
    first = capture(IMAGE, project, tmp_path / "first")
    second = capture(IMAGE, project, tmp_path / "second")
    assert first == second
    assert first["routine"] == "wayfinding-v1" and first["rendered"] is True
    assert len(json.dumps(first)) <= 16384 and "127.0.0.1" not in json.dumps(first)
    metrics = cast(dict[str, float], first["metrics"])
    assert metrics["reachability"] == 1.0 and metrics["site_health"] == 1.0
    for state_data in cast(dict[str, dict[str, object]], first["states"]).values():
        labels = [c[0] for c in cast(list[list[str]], state_data["candidates"])]
        assert not any("Hidden TrailPro" in lbl for lbl in labels)


@browser
def test_wayfinding_audit_penalizes_mega_menu_overload(tmp_path: Path) -> None:
    clean = capture(IMAGE, build_clean_site(tmp_path / "clean"), tmp_path / "out_clean")
    mega = capture(IMAGE, build_clean_site(tmp_path / "mega", extra_nav_links=80), tmp_path / "out_mega")
    clean_m = cast(dict[str, float], clean["metrics"])
    mega_m = cast(dict[str, float], mega["metrics"])
    assert mega_m["on_page_efficiency"] < clean_m["on_page_efficiency"]
    assert len(json.dumps(mega)) <= 16384


@browser
def test_project_without_index_is_not_rendered(tmp_path: Path) -> None:
    project = tmp_path / "empty"
    project.mkdir()
    (project / "README.md").write_text("Nothing here\n")
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["site"] is None and summary["rendered"] is False
