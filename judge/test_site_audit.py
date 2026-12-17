"""The fixed website audit: limits from its definition; in a real judge image, repeat captures and planted defects."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import cast

import pytest

from . import judge, site_audit

IMAGE = os.environ.get("FH_RUNNER_BROWSER_IMAGE", "")
browser = pytest.mark.skipif(
    os.environ.get("FH_RUNNER_IMAGE_TEST") != "1" or not IMAGE,
    reason="Set FH_RUNNER_IMAGE_TEST=1 and FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium",
)
SCRIPT = (
    "python3 -I /usr/local/bin/site-audit >/out/summary.json || exit 1; cp /tmp/visual/*.png /out/ 2>/dev/null; exit 0"
)
# The same for a project that serves itself, as a web application does.
RUNNING = (
    "python3 -I /submission/serve.py & "
    "for _ in $(seq 100); do python3 -c 'import socket; socket.create_connection((\"localhost\", 8000))' && break; "
    "sleep 0.1; done 2>/dev/null; "
) + SCRIPT.replace("site-audit >", "site-audit http://localhost:8000/ >")


def capture(image: str, site: Path, out: Path, script: str = SCRIPT) -> dict[str, object]:
    """Audit one site in a networkless container shaped like the judge's application sandbox.

    Raises:
        RuntimeError: The audit itself failed.
    """
    out.mkdir(parents=True)
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "--memory", "2g", "--pids-limit", "512",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
            "--env", "HOME=/nonexistent", "--env", "XDG_CACHE_HOME=/tmp/.cache",
            "--mount", f"type=bind,src={site.resolve()},dst=/submission,readonly",
            "--mount", f"type=bind,src={out.resolve()},dst=/out",
            "--entrypoint", "/bin/sh", image, "-c", script,
        ],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise RuntimeError(f"site-audit failed: {result.stderr[-2000:]}")
    return json.loads((out / "summary.json").read_text())


def digests(out: Path) -> dict[str, str]:
    """SHA-256 of every screenshot of one capture, by filename."""
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(out.glob("*.png"))}


HEAD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Bakery</title>"""
LOAF = """<svg width="240" height="160" viewBox="0 0 240 160" role="img" aria-label="A loaf of bread">
<rect width="240" height="160" fill="#f4e6d0"/><ellipse cx="120" cy="90" rx="90" ry="45" fill="#b5651d"/></svg>"""
# Clean: readable text and an inline SVG of meaningful size.
CLEAN = f"""{HEAD}<style>body {{ font: 16px/1.5 sans-serif; margin: 24px; color: #222; background: #fff; }}</style>
</head><body><h1>Maple Street Bakery</h1>{LOAF}
<p>Bread, buns and rye, baked on the premises every morning.</p>
<h2>Opening hours</h2><p>Tuesday to Sunday, 7:00 to 15:00.</p></body></html>
"""
# Contrast only: three pale footer lines among few text elements, with a loaded image-like element.
PALE = f"""{HEAD}<style>body {{ font: 16px/1.5 sans-serif; margin: 8px; }} .footer p {{ color: #bbbbbb; }}</style>
</head><body><h1>Maple Street Bakery</h1>{LOAF}
<p>Everything is mixed, shaped and baked on the premises every morning.</p>
<div class="footer"><p>Maple Street Bakery</p><p>12 Maple Street</p><p>Closed on Mondays</p></div></body></html>
"""
# A missing image, a block wider than a phone and two headings drawn on top of each other; no loaded imagery.
BROKEN = f"""{HEAD}<style>body {{ font-family: serif; margin: 8px; }}
.stage {{ position: relative; height: 90px; }}
.stage h1, .stage h2 {{ position: absolute; top: 10px; left: 10px; margin: 0; font-size: 40px; }}
.wide {{ width: 900px; background: #eee; padding: 10px; }}</style>
</head><body><div class="stage"><h1>Maple Street Bakery</h1><h2>Fresh bread every morning</h2></div>
<img src="img/hero.jpg" alt="Our bakery">
<div class="wide"><p>Sourdough loaf: slow-fermented for 24 hours, with a crackling crust. £4.80</p>
<p>Opening hours: Tuesday to Sunday, 7:00 to 15:00.</p></div></body></html>
"""


def site(root: Path, page: str) -> Path:
    """A project holding one page as its index.html."""
    root.mkdir()
    (root / "index.html").write_text(page)
    return root


@browser
@pytest.mark.parametrize(
    ("page", "defects", "present"),
    [(CLEAN, [], True), (PALE, ["contrast"], True), (BROKEN, ["assets", "overflow", "overlap"], False)],
    ids=["clean", "contrast", "broken"],
)
def test_audit_repeats_exactly_and_finds_the_planted_defects(
    tmp_path: Path, page: str, defects: list[str], present: bool
) -> None:
    project = site(tmp_path / "project", page)
    first = capture(IMAGE, project, tmp_path / "first")
    second = capture(IMAGE, project, tmp_path / "second")
    assert first == second
    assert digests(tmp_path / "first") == digests(tmp_path / "second")
    assert sorted(digests(tmp_path / "first")) == ["desktop-second.png", "desktop-top.png", "mobile-top.png"]
    assert first["routine"] == "visual-v1" and first["rendered"] is True
    assert first["defects"] == defects
    imagery = first["imagery"]
    assert isinstance(imagery, dict) and imagery["present"] is present
    assert len(json.dumps(first)) <= 16384 and "127.0.0.1" not in json.dumps(first)


# An application whose first page is given by the test; only /me asks for a signed-in visitor.
SERVE = """import http.server, pathlib, time
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.partition("?")[0]
        if path == "/slow":
            time.sleep(3)
        status = {"/": STATUS, "/login": 200, "/slow": 200}.get(path, 401 if path == "/me" else 404)
        body = pathlib.Path("/submission", "index.html" if path == "/" else "login.html").read_bytes()
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass
http.server.ThreadingHTTPServer(("", 8000), Handler).serve_forever()
"""
SIGN_IN = "<script>fetch('/me').then(r => { if (r.status === 401) location.href = '/login'; })</script>"
CANCEL = (
    "<script>const c = new AbortController(); fetch('/slow', {signal: c.signal}).catch(() => {}); c.abort();</script>"
)


@browser
@pytest.mark.parametrize(
    ("status", "page", "expected"),
    [
        (401, CLEAN, {"rendered": True, "status": 401, "defects": []}),
        (200, HEAD + SIGN_IN + "</head><body>Loading</body></html>", {"rendered": True, "defects": []}),
        (200, HEAD + "<script>location.href = '/login'</script></head></html>", {"rendered": True, "defects": []}),
        (200, CLEAN.replace("</body>", CANCEL + "</body>"), {"rendered": True, "defects": []}),
        (200, CLEAN.replace("</body>", "<img src='/gone.png'></body>"), {"rendered": True, "defects": ["assets"]}),
        (200, HEAD + "<script>setTimeout(() => location.reload(), 200)</script></head><body>Again</body></html>",
         {"rendered": False, "unsettled": True}),
        (500, CLEAN, {"rendered": False, "status": 500}),
    ],
    ids=["sign-in-status", "sign-in-script", "redirect-script", "cancelled", "missing-asset", "restless", "error"],
)  # fmt: skip
def test_a_running_application_is_audited_where_a_visitor_ends_up(
    tmp_path: Path, status: int, page: str, expected: dict[str, object]
) -> None:
    project = site(tmp_path / "project", page)
    (project / "login.html").write_text(CLEAN)
    (project / "serve.py").write_text(SERVE.replace("STATUS", str(status)))
    summary = capture(IMAGE, project, tmp_path / "out", RUNNING)
    assert {key: summary.get(key) for key in expected} == expected, summary


@browser
def test_a_static_site_that_moves_on_by_script_is_audited_at_its_destination(tmp_path: Path) -> None:
    project = site(tmp_path / "project", HEAD + "<script>location.replace('home.html')</script></head></html>")
    (project / "home.html").write_text(CLEAN)
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["rendered"] is True and summary["defects"] == []


@browser
def test_project_without_index_is_no_site(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "README.md").write_text("No site here\n")
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["site"] is None and summary["rendered"] is False and digests(tmp_path / "out") == {}


@browser
def test_long_failing_paths_keep_the_summary_within_the_capture_bound(tmp_path: Path) -> None:
    images = "".join(f'<img src="/{letter * 3000}.png" alt="">' for letter in "abcdef")
    project = site(tmp_path / "project", CLEAN.replace("</body>", f"{images}</body>"))
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["defects"] == ["assets"] and summary["failed_request_count"] == 6
    assert len(json.dumps(summary)) <= 16384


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


@browser
def test_benign_layering_is_not_overlapping_text(tmp_path: Path) -> None:
    project = tmp_path / "project"
    project.mkdir()
    (project / "index.html").write_text(BENIGN)
    summary = capture(IMAGE, project, tmp_path / "out")
    assert summary["overlaps"] == {"1280": 0, "390": 0} and summary["defects"] == []


def statements(category: dict[str, object], key: str) -> list[dict[str, object]]:
    """The rules, requirements or caps one category of a check definition lists."""
    return cast(list[dict[str, object]], category.get(key, []))


def test_render_rules_name_exactly_the_audit_findings() -> None:
    render = next(c for c in judge.check_categories("visual-v1") if c["name"] == "render")
    rules = cast(list[dict[str, object]], render["rules"])
    assert {rule["finding"] for rule in rules} == set(site_audit.AUDIT_FINDINGS)


def test_audit_thresholds_and_viewports_come_from_the_definition() -> None:
    assert site_audit.LIMITS == {
        "R2": {"tolerance_px": 1},
        "R3": {"min_overlap_share": 0.3, "min_box_px": 2},
        "R4": {"min_font_px": 12, "max_share": 0.2},
        "R5": {"min_elements": 3, "min_share": 0.05},
        "P1": {"min_side_px": 100, "min_area_px": 22500},
    }
    assert "const LIMITS = " in site_audit.measure_script()
    assert (site_audit.DESKTOP, site_audit.TABLET, site_audit.MOBILE) == ((1280, 800), (768, 1024), (390, 844))


def test_statements_name_only_the_definition_viewports() -> None:
    definition = judge.check_definition("visual-v1")
    widths = {str(size[0]) for size in cast(dict[str, list[int]], definition["viewports"]).values()}
    named = 0
    for category in judge.check_categories("visual-v1"):
        for item in (item for key in ("rules", "requires", "caps") for item in statements(category, key)):
            for phrase in re.findall(r"[Aa]t ([0-9, andor]+) pixels wide", cast(str, item["statement"])):
                named += 1
                assert set(re.findall(r"[0-9]+", phrase)) <= widths, item["id"]
    assert named == 6
