"""Unit and container browser tests for the wayfinding-v1 audit script."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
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
    """Run wayfinding-audit inside a networkless application sandbox container, keeping its audit.json in `out`.

    Raises:
        RuntimeError: The audit container exited non-zero.
    """
    out.mkdir(parents=True, exist_ok=True)
    script = (
        "python3 -I /usr/local/bin/wayfinding-audit >/out/summary.json"
        " && { cp /tmp/wayfinding/audit.json /out/ 2>/dev/null; true; }"
    )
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
    printed = (out / "summary.json").read_text()
    assert len(printed) <= 16384
    return judge.wayfinding_audit_summary({"outcome": {"exit_code": 0, "stdout": printed}})


def build_clean_site(
    root: Path, *, hidden_links: bool = False, extra_nav_links: int = 0, home: str = "", footer: str = ""
) -> Path:
    """Create a small static multi-page catalog fixture; `home` joins the landing page, `footer` every page."""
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
    end = f"</main>{footer}</body></html>"
    (root / "index.html").write_text(
        f"{head}{nav}<main><h1>Trail Gear</h1><p>Choose a section above.</p>{hidden}{home}{end}"
    )
    (root / "lighting.html").write_text(
        f"{head}{nav}<main><h1>Lighting</h1><a href='trailpro.html'>TrailPro 600 Headlamp</a>{end}"
    )
    (root / "trailpro.html").write_text(
        f"{head}{nav}<main><h1>TrailPro 600 Headlamp</h1>"
        f"<table><tr><th>Medium Runtime</th><td>14 hours</td></tr></table>{end}"
    )
    (root / "warranty.html").write_text(
        f"{head}{nav}<main><h1>Warranty</h1><p>Manufacturing defects covered for 5 years.</p>{end}"
    )
    for i in range(extra_nav_links):
        (root / f"promo-{i}.html").write_text(f"{head}{nav}<main><h1>Deal {i}</h1>{end}")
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


def summary_of(screens: int, options: int, label: Callable[[int, int], str]) -> dict[str, object]:
    """An audit summary with one goal per screen, whose correct option is the last one."""
    states = {
        f"S{s}": {"headings": ["Heading"], "candidates": [[label(s, i), "Section"] for i in range(options)]}
        for s in range(screens)
    }
    return {
        "routine": "wayfinding-v1",
        "rendered": True,
        "crawl_limit": None,
        "metrics": {"reachability": 1.0, "site_health": 1.0, "click_efficiency": 0.7, "on_page_efficiency": 0.6},
        "states": states,
        "goal_outcomes": [
            {"id": f"g{s}", "steps": [{"state_id": f"S{s}", "correct": [[label(s, options - 1), "Section"]]}]}
            for s in range(screens)
        ],
    }


def read_back(printed: str) -> dict[str, object]:
    """What the judge reads from the audit's printed summary."""
    return judge.wayfinding_audit_summary({"outcome": {"exit_code": 0, "stdout": printed}})


def test_printed_summary_keeps_every_option_of_large_screens() -> None:
    summary = summary_of(20, 100, lambda s, i: f"Northwind trail product {s * 100 + i}")
    printed = wayfinding_audit.printed_summary(summary)
    assert len(json.dumps(summary)) > 16384 >= len(printed)
    assert read_back(printed) == summary


def random_label(screen: int, option: int) -> str:
    """A label that does not compress."""
    return hashlib.sha256(f"{screen}-{option}".encode()).hexdigest()


def repeated_label(_screen: int, option: int) -> str:
    """A label that every screen repeats, so it compresses well but is large when retained."""
    return f"The same very long navigation label on every page {option}"


@pytest.mark.parametrize(
    ("screens", "options", "label"), [(20, 200, random_label), (40, 300, repeated_label)], ids=["random", "repeated"]
)
def test_printed_summary_reports_options_that_do_not_fit(
    screens: int, options: int, label: Callable[[int, int], str]
) -> None:
    printed = wayfinding_audit.printed_summary(summary_of(screens, options, label))
    assert len(printed) <= 16384
    summary = read_back(printed)
    assert summary["crawl_limit"] == "output" and summary["states"] == {}
    goals = judge.parse_wayfinding_goals([{**GOALS[0], "id": f"g{s}"} for s in range(20)])
    outcomes = [{**goal, "reachable": True} for goal in cast(list[dict[str, object]], summary["goal_outcomes"])]
    assert len(outcomes) == screens
    assert judge.compute_wayfinding_score({**summary, "goal_outcomes": outcomes}, goals, {})["label_clarity"] == 0.0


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


@browser
def test_broken_link_on_every_page_counts_once(tmp_path: Path) -> None:
    site = build_clean_site(tmp_path / "project", footer="<footer><p><a href='privacy.html'>Privacy</a></p></footer>")
    summary = capture(IMAGE, site, tmp_path / "out")
    assert summary["broken_link_count"] == 1 and summary["broken_asset_count"] == 0
    # Four distinct destinations were clicked: three pages and the missing one.
    assert cast(dict[str, float], summary["metrics"])["site_health"] == 0.75


@browser
def test_missing_image_on_the_landing_page_costs_points_but_breaks_no_link(tmp_path: Path) -> None:
    site = build_clean_site(tmp_path / "project", home="<img src='hero.png' alt='' width='200' height='100'>")
    summary = capture(IMAGE, site, tmp_path / "out")
    assert summary["broken_link_count"] == 0 and summary["broken_asset_count"] == 1
    metrics = cast(dict[str, float], summary["metrics"])
    # Three pages and the image were checked; the working links were followed.
    assert metrics["site_health"] == 0.75 and metrics["reachability"] == 1.0
    audit = json.loads((tmp_path / "out" / "audit.json").read_text())
    assert [asset["url"] for asset in audit["broken_assets"]] == ["/hero.png"]


@browser
def test_missing_image_on_every_page_counts_once(tmp_path: Path) -> None:
    site = build_clean_site(tmp_path / "project", footer="<footer><img src='logo.png' alt='Trail Gear'></footer>")
    summary = capture(IMAGE, site, tmp_path / "out")
    assert summary["broken_link_count"] == 0 and summary["broken_asset_count"] == 1
    metrics = cast(dict[str, float], summary["metrics"])
    assert metrics["site_health"] == 0.75 and metrics["reachability"] == 1.0


@browser
def test_control_that_cannot_be_clicked_is_not_broken(tmp_path: Path) -> None:
    covered = (
        "<div style='position:relative;margin-top:1200px'><a href='about.html'>About us</a>"
        "<div style='position:absolute;inset:0;background:#fff'></div></div>"
    )
    site = build_clean_site(tmp_path / "project", home=covered)
    (site / "about.html").write_text("<!doctype html><h1>About</h1>")
    summary = capture(IMAGE, site, tmp_path / "out")
    assert summary["broken_link_count"] == 0
    assert cast(dict[str, float], summary["metrics"])["site_health"] == 1.0


@browser
def test_view_whose_address_does_not_reload_is_not_explored(tmp_path: Path) -> None:
    # The view's address is a history entry the static server does not know, so restoring it fails.
    view = (
        "<button id='team'>Our team</button><script>team.onclick = () => {"
        " history.pushState({}, '', 'team'); document.querySelector('main').innerHTML ="
        " '<h1>Team</h1><button>Show founders</button><button>Show guides</button>'; };</script>"
    )
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=view), tmp_path / "out")
    assert summary["broken_link_count"] == 0 and summary["broken_asset_count"] == 0
    assert cast(dict[str, float], summary["metrics"])["site_health"] == 1.0


@browser
def test_search_that_filters_after_a_debounce_works(tmp_path: Path) -> None:
    search = (
        "<input type='search' id='q' placeholder='Search'><ul id='r'></ul><script>let t;"
        "q.oninput = () => { clearTimeout(t); t = setTimeout(() => {"
        " r.innerHTML = '<li>Result: TrailPro 600 Headlamp</li>'; }, 500); };</script>"
    )
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=search), tmp_path / "out")
    assert summary["search_probe"] == {"present": True, "works": True}


@browser
def test_search_that_runs_on_enter_works(tmp_path: Path) -> None:
    search = (
        "<input type='search' id='q' placeholder='Search'><ul id='r'></ul><script>q.onkeydown = e => {"
        " if (e.key === 'Enter') r.innerHTML = '<li>Result: TrailPro 600 Headlamp</li>'; };</script>"
    )
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=search), tmp_path / "out")
    assert summary["search_probe"] == {"present": True, "works": True}


@browser
def test_search_form_that_opens_a_results_page_works(tmp_path: Path) -> None:
    search = "<form action='results.html'><input type='search' name='q' placeholder='Search'></form>"
    site = build_clean_site(tmp_path / "project", home=search)
    (site / "results.html").write_text(
        "<!doctype html><h1>Results</h1><p id='r'></p><script>"
        "r.textContent = 'Found ' + new URLSearchParams(location.search).get('q') + ' 600 Headlamp';</script>"
    )
    assert capture(IMAGE, site, tmp_path / "out")["search_probe"] == {"present": True, "works": True}


@browser
def test_disabled_controls_are_neither_broken_nor_options(tmp_path: Path) -> None:
    buttons = "<p><button disabled>Previous</button> <button aria-disabled='true'>Next</button></p>"
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=buttons), tmp_path / "out")
    assert summary["broken_link_count"] == 0
    landing = cast(dict[str, dict[str, list[list[str]]]], summary["states"])["S0"]["candidates"]
    assert [label for label, _ in landing] == ["Home", "Lighting", "Warranty"]


@browser
def test_every_crawl_step_starts_without_stored_data(tmp_path: Path) -> None:
    # The banner stays away once dismissed, so replaying its dismissal needs the first visit's empty storage.
    banner = (
        "<div id='banner' hidden><p>We use cookies.</p><button id='ok'>Accept cookies</button></div>"
        "<button id='tips'>Show tips</button><p id='tip' hidden>Pack light and early.</p><script>"
        "const seen = () => localStorage.ok || sessionStorage.ok || document.cookie.includes('ok');"
        "banner.hidden = Boolean(seen()); tips.onclick = () => { tip.hidden = false; };"
        "ok.onclick = () => { localStorage.ok = sessionStorage.ok = 1; document.cookie = 'ok=1';"
        " banner.hidden = true; };"
        "</script>"
    )
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=banner), tmp_path / "out")
    metrics = cast(dict[str, float], summary["metrics"])
    assert metrics["reachability"] == 1.0 and metrics["site_health"] == 1.0
    assert summary["crawl_limit"] is None


@browser
def test_links_far_down_a_screen_are_followed(tmp_path: Path) -> None:
    site = build_clean_site(tmp_path / "project")
    items = "".join(f"<p><a href='#item-{i}'>Item {i}</a></p>" for i in range(120))
    (site / "index.html").write_text(
        f"<!doctype html><nav><a href='lighting.html'>Lighting</a></nav><h1>Trail Gear</h1>{items}"
        "<footer><p><a href='warranty.html'>Warranty</a></p></footer>"
    )
    summary = capture(IMAGE, site, tmp_path / "out")
    warranty = next(
        g for g in cast(list[dict[str, object]], summary["goal_outcomes"]) if g["id"] == "warranty-duration"
    )
    assert warranty["steps"] == [{"state_id": "S0", "correct": [["Warranty", ""]]}]
    landing = cast(dict[str, dict[str, list[list[str]]]], summary["states"])["S0"]["candidates"]
    assert ["Warranty", ""] in landing and len(landing) == 122


@browser
def test_search_that_never_filters_is_broken(tmp_path: Path) -> None:
    search = "<input type='search' placeholder='Search'>"
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=search), tmp_path / "out")
    assert summary["search_probe"] == {"present": True, "works": False}


@browser
def test_crawl_reports_when_it_stops_at_the_state_limit(tmp_path: Path) -> None:
    assert capture(IMAGE, build_clean_site(tmp_path / "small"), tmp_path / "out_small")["crawl_limit"] is None
    # 60 more sections with two pages each make 184 states.
    large = build_clean_site(tmp_path / "large", extra_nav_links=60)
    for page in range(60):
        links = "".join(f"<p><a href='extra-{page}-{i}.html'>Item {page} {i}</a></p>" for i in range(2))
        (large / f"promo-{page}.html").write_text(f"<!doctype html><h1>Deal {page}</h1>{links}")
        for i in range(2):
            (large / f"extra-{page}-{i}.html").write_text(f"<!doctype html><h1>Item {page} {i}</h1>")
    summary = capture(IMAGE, large, tmp_path / "out_large")
    assert summary["crawl_limit"] == "states" and summary["states_crawled"] == 150
