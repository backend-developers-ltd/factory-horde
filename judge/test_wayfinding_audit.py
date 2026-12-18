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
            "HOME=/nonexistent",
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


def test_printed_summary_raises_runtime_error_when_screenless_summary_exceeds_limit() -> None:
    oversized: dict[str, object] = {
        "routine": "wayfinding-v1",
        "site": "x" * 17_000,
        "rendered": True,
        "crawl_limit": None,
        "metrics": {"reachability": 1.0, "site_health": 1.0, "click_efficiency": 1.0, "on_page_efficiency": 1.0},
        "states": {},
        "goal_outcomes": [],
    }
    with pytest.raises(RuntimeError, match="Wayfinding summary exceeds output bound"):
        wayfinding_audit.printed_summary(oversized)


def test_classify_href_distinguishes_interactive_fragment_and_static_urls() -> None:
    base = "http://127.0.0.1:8000/docs/index.html"
    for interactive in ("", "   ", "#", " #! ", "javascript:void(0)", "  JavaScript:openModal()"):
        assert wayfinding_audit.classify_href(base, interactive) == wayfinding_audit.LinkTarget("", False, False)
    assert wayfinding_audit.classify_href(base, "#/pricing") == wayfinding_audit.LinkTarget(
        "http://127.0.0.1:8000/docs/index.html#/pricing", False, True
    )
    assert wayfinding_audit.classify_href(base, "#tab-2") == wayfinding_audit.LinkTarget(
        "http://127.0.0.1:8000/docs/index.html#tab-2", False, True
    )
    assert wayfinding_audit.classify_href(base, "../lighting.html") == wayfinding_audit.LinkTarget(
        "http://127.0.0.1:8000/lighting.html", True, False
    )
    assert wayfinding_audit.classify_href(base, "lighting.html#specs") == wayfinding_audit.LinkTarget(
        "http://127.0.0.1:8000/docs/lighting.html#specs", True, False
    )


def crawl_state(
    state_id: str,
    depth: int,
    *,
    controls: list[dict[str, object]] | None = None,
    blocks: list[dict[str, object]] | None = None,
    visible_text: str = "",
    headings: list[str] | None = None,
    visible_direct_nav: int = 1,
) -> dict[str, object]:
    """Build one synthetic crawl state dictionary for testing score_crawl."""
    return {
        "state_id": state_id,
        "depth": depth,
        "info": {
            "url": f"http://127.0.0.1:8000/{state_id}.html",
            "overflow": False,
            "visible_direct_nav": visible_direct_nav,
            "headings": headings or [state_id],
            "blocks": blocks or [],
            "visible_text": visible_text,
            "controls": controls or [],
        },
    }


def crawl_ctrl(label: str, *, parent_heading: str = "", y: int = 100, in_nav: bool = False) -> dict[str, object]:
    """Build one synthetic control entry for testing score_crawl."""
    return {
        "dom_index": 0,
        "tag": "A",
        "label": label,
        "href": f"{label.lower()}.html",
        "in_nav": in_nav,
        "is_menu_toggle": False,
        "above_fold": True,
        "y": y,
        "parent_heading": parent_heading,
    }


@pytest.mark.parametrize(
    ("s1_controls", "s2_controls", "edge1_nav", "edge2_nav", "edge1_y", "edge2_y"),
    [
        (1, 4, False, True, 40, 400),
        (5, 2, True, True, 40, 300),
        (2, 2, True, True, 300, 80),
    ],
    ids=["prefer-in-nav", "prefer-fewer-target-controls", "prefer-smaller-y"],
)
def test_score_crawl_tie_breaking_picks_best_shortest_path_branch(
    s1_controls: int,
    s2_controls: int,
    edge1_nav: bool,
    edge2_nav: bool,
    edge1_y: int,
    edge2_y: int,
) -> None:
    states = {
        "S0": crawl_state("S0", 0, controls=[crawl_ctrl("Card link"), crawl_ctrl("Nav link", in_nav=True)]),
        "S1": crawl_state("S1", 1, controls=[crawl_ctrl(f"Opt {i}") for i in range(s1_controls)]),
        "S2": crawl_state("S2", 1, controls=[crawl_ctrl(f"Alt {i}") for i in range(s2_controls)]),
        "S3": crawl_state(
            "S3",
            2,
            visible_text="TrailPro 600 medium runtime 14 hours",
            blocks=[{"text": "TrailPro 600: 14 hours", "y": 120, "structured": True}],
        ),
    }
    edges = [
        {"from": "S0", "to": "S1", "label": "Card link", "parent_heading": "", "y": edge1_y, "in_nav": edge1_nav},
        {"from": "S0", "to": "S2", "label": "Nav link", "parent_heading": "", "y": edge2_y, "in_nav": edge2_nav},
        {"from": "S1", "to": "S3", "label": "S1 Details", "parent_heading": "", "y": 100, "in_nav": False},
        {"from": "S2", "to": "S3", "label": "S2 Details", "parent_heading": "", "y": 100, "in_nav": False},
    ]
    result = wayfinding_audit.score_crawl(
        states=states,
        edges=edges,
        goals=[GOALS[0]],
        broken_links={},
        checked_links={"http://127.0.0.1:8000/s1.html"},
        broken_assets={},
        mobile_check={"overflow": False, "nav_above_fold": True},
        search_probe={"present": False, "works": None},
    )
    outcomes = cast(list[dict[str, object]], result["goal_outcomes"])
    steps = cast(list[dict[str, object]], outcomes[0]["steps"])
    assert steps == [
        {"state_id": "S0", "correct": [["Card link", ""], ["Nav link", ""]]},
        {"state_id": "S2", "correct": [["S2 Details", ""]]},
    ]


def test_score_crawl_min_depth_zero_deduplicates_landing_controls() -> None:
    states = {
        "S0": crawl_state(
            "S0",
            0,
            visible_text="TrailPro 600 medium runtime 14 hours",
            blocks=[{"text": "TrailPro 600: 14 hours", "y": 100, "structured": True}],
            controls=[
                crawl_ctrl("Shop"),
                crawl_ctrl("Shop"),
                crawl_ctrl("Specs", parent_heading="TrailPro"),
                crawl_ctrl("Specs", parent_heading="TrailPro"),
                crawl_ctrl("Warranty"),
            ],
        )
    }
    result = wayfinding_audit.score_crawl(
        states=states,
        edges=[],
        goals=[GOALS[0]],
        broken_links={},
        checked_links=set(),
        broken_assets={},
        mobile_check={"overflow": False, "nav_above_fold": True},
        search_probe={"present": False, "works": None},
    )
    out = cast(list[dict[str, object]], result["goal_outcomes"])[0]
    assert out["min_depth"] == 0 and out["steps"] == []
    assert out["options_scanned"] == 3
    expected_scroll = round(100 / wayfinding_audit.DESKTOP[1], 2)
    expected_friction = wayfinding_audit.screen_scan_cost(3) + expected_scroll
    expected_eff = round(1.0 / (1.0 + wayfinding_audit.LIMITS["on_page_slope"] * expected_friction), 4)
    assert out["on_page_efficiency"] == expected_eff


def button(label: str, heading: str) -> dict[str, object]:
    """One extracted button without a link."""
    return {"tag": "BUTTON", "label": label, "parent_heading": heading, "href": ""}


def screen(text: str, *controls: tuple[str, str]) -> dict[str, object]:
    """Extracted info of one screen with its visible text and (label, parent heading) buttons."""
    return {"visible_text": text, "controls": [button(*control) for control in controls]}


def untried(
    history: list[tuple[dict[str, object], tuple[str, str] | int]],
    info: dict[str, object],
    failed: list[list[tuple[str, str]]] | None = None,
) -> list[str]:
    """Label/heading of each control on `info` that `tried_controls` leaves to be pressed.

    A step's clicked control is a (label, heading) button or its position on the earlier screen. Equal controls
    get their order on `info` appended, from 1. `failed` lists, per step of `history`, the controls that could not
    be clicked on its screen.
    """
    key = wayfinding_audit.control_key
    failed = failed or [[] for _ in history]
    steps = [
        wayfinding_audit.Step(
            earlier,
            wayfinding_audit.control_keys(earlier)[clicked] if isinstance(clicked, int) else key(button(*clicked)),
            {key(button(*c)) for c in not_clicked},
        )
        for (earlier, clicked), not_clicked in zip(history, failed, strict=True)
    ]
    tried = wayfinding_audit.tried_controls(steps, info)
    keys = wayfinding_audit.control_keys(info)
    repeated = {k._replace(nth=0) for k in keys if k.nth}
    return [
        f"{c['label']}/{c['parent_heading']}" + (f" ({k.nth + 1})" if k._replace(nth=0) in repeated else "")
        for c, k in zip(cast(list[dict[str, object]], info["controls"]), keys, strict=True)
        if k not in tried
    ]


ADD_0, ADD_1 = ("Add to cart", "Lamp 0"), ("Add to cart", "Lamp 1")


def test_a_cart_count_needs_no_more_presses() -> None:
    shop = screen("Shop\nLamp 0\nLamp 1\nCart", ADD_0, ADD_1)
    one = screen("Shop\nLamp 0\nLamp 1\nCart (1)", ADD_0, ADD_1)
    two = screen("Shop\nLamp 0\nLamp 1\nCart (2)", ADD_0, ADD_1)
    assert untried([(shop, ADD_0)], one) == []
    assert untried([(shop, ADD_0), (one, ADD_0)], two) == []
    assert untried([(shop, ADD_0), (one, ADD_1)], two) == []


def test_a_cart_listing_names_presses_only_the_button_just_clicked_again() -> None:
    shop = screen("Shop\nCart", ADD_0, ADD_1)
    one = screen("Shop\nCart (1) Lamp 0", ADD_0, ADD_1)
    again = screen("Shop\nCart (2) Lamp 0", ADD_0, ADD_1)
    assert untried([(shop, ADD_0)], one) == ["Add to cart/Lamp 0"]
    assert untried([(shop, ADD_0), (one, ADD_0)], again) == []


def test_a_cart_repeating_names_already_shown_needs_no_more_presses() -> None:
    shop = screen("Shop\nLamp 0\nLamp 1\nCart", ADD_0, ADD_1)
    one = screen("Shop\nLamp 0\nLamp 1\nCart: Lamp 0", ADD_0, ADD_1)
    two = screen("Shop\nLamp 0\nLamp 1\nCart: Lamp 0, Lamp 0", ADD_0, ADD_1)
    assert untried([(shop, ADD_0)], one) == []
    assert untried([(shop, ADD_0), (one, ADD_0)], two) == []


def test_a_next_page_of_a_catalog_tries_its_equal_buttons() -> None:
    details, nxt = ("View details", ""), ("Next page", "")
    first = screen("Amber lamp\nBirch lamp", details, details, nxt)
    second = screen("Cedar lamp\nDune lamp", details, details, nxt)
    assert untried([(first, nxt)], second) == ["View details/ (1)", "View details/ (2)", "Next page/"]


def test_a_page_whose_dialog_is_closed_again_is_recognised() -> None:
    shop = screen("Shop\nCart", ADD_0, ADD_1)
    dialog = screen("Added", ("Continue shopping", ""))
    back = screen("Shop\nCart (1) Lamp 0", ("In cart, add another", "Lamp 0"), ADD_1)
    continued = ("Continue shopping", "")
    assert untried([(shop, ADD_0), (dialog, continued)], back) == ["In cart, add another/Lamp 0"]
    # Compared with the dialog alone, every button of the page would look new.
    assert len(untried([(dialog, continued)], back)) == 2


def test_a_next_button_stays_untried_while_the_text_changes() -> None:
    nxt = ("Next", "")
    overview, weight = screen("Overview", nxt), screen("Weight 120 g", nxt)
    assert untried([(overview, nxt)], weight) == ["Next/"]


def test_a_click_that_opens_a_different_view_tries_everything() -> None:
    tabs = screen("Product", ("Overview", ""), ("Specs", ""))
    specs = screen("Specs\nWeight 120 g", ("Specs", ""), ("Back", ""), ("Buy", ""))
    assert untried([(tabs, ("Specs", ""))], specs) == ["Specs/", "Back/", "Buy/"]


def test_controls_that_could_not_be_clicked_are_not_tried() -> None:
    accept, faq, terms = ("Accept cookies", ""), ("FAQ", ""), ("Terms", "")
    consent = screen("Cookies?\nShop", accept, faq, terms)
    shop = screen("Shop", faq, terms)
    # The dialog covered both links, so closing it leaves them to be pressed.
    assert untried([(consent, accept)], shop, [[faq, terms]]) == ["FAQ/", "Terms/"]
    # A link that another earlier screen could click stays tried.
    terms_shown = screen("Shop\nTerms of sale", faq, terms)
    assert untried([(consent, accept), (shop, terms)], terms_shown, [[faq, terms], []]) == ["Terms/"]


def test_buttons_shown_by_load_more_are_untried() -> None:
    details, more = ("View details", ""), ("Load more", "")
    six = screen("Amber lamps", *[details] * 6, more)
    twelve = screen("Amber lamps\nBirch lamps", *[details] * 12, more)
    assert untried([(six, more)], twelve) == [*(f"View details/ ({n})" for n in range(7, 13)), "Load more/"]


def test_identical_add_buttons_press_only_the_one_just_clicked_again() -> None:
    add = ("Add to cart", "")
    shop = screen("Shop\nCart", add, add, add)
    one = screen("Shop\nCart (1) Lamp 1", add, add, add)
    again = screen("Shop\nCart (2) Lamp 1", add, add, add)
    assert untried([(shop, 1)], one) == ["Add to cart/ (2)"]
    assert untried([(shop, 1), (one, 1)], again) == []


def test_an_identical_button_that_changed_its_label_is_the_only_new_one() -> None:
    add = ("Add to cart", "")
    shop = screen("Shop\nCart", add, add, add)
    one = screen("Shop\nCart (1) Lamp 1", add, ("In cart, add another", ""), add)
    assert untried([(shop, 1)], one) == ["In cart, add another/"]


def test_controls_under_a_dialog_shown_again_stay_tried() -> None:
    faq, continued = ("FAQ", ""), ("Continue shopping", "")
    shop = screen("Shop\nCart", ADD_0, ADD_1, faq)
    dialog = screen("Added\nCart Lamp 0", continued, faq)
    back = screen("Shop\nCart Lamp 0", ADD_0, ADD_1, faq)
    again = screen("Added\nCart Lamp 0, Lamp 1", continued, faq)
    # The dialog covered the link; nothing suggests it can be clicked while the same dialog is open again.
    assert untried([(shop, ADD_0), (dialog, continued), (back, ADD_1)], again, [[], [faq], []]) == []
    # Once the dialog is closed, the link that no other step clicked is left to be pressed.
    assert untried([(dialog, continued)], back, [[faq]]) == ["Add to cart/Lamp 0", "Add to cart/Lamp 1", "FAQ/"]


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
def test_links_under_a_dialog_shown_on_load_are_followed_once_it_is_closed(tmp_path: Path) -> None:
    # The links lie below the viewport, so they are listed while the dialog still covers the page.
    links = "".join(f"<p><a href='missing-{i}.html'>Missing {i}</a></p>" for i in range(2))
    body = (
        f"<p>Runtime 14 hours</p><div style='margin-top:1200px'>{links}</div>"
        "<div id=consent style='position:fixed;inset:0;background:#fff'>"
        "<button onclick='consent.remove()'>Accept cookies</button></div>"
    )
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>TrailPro 600</h1>{body}")
    goal: dict[str, object] = {
        "id": "runtime",
        "goal": "Find the runtime.",
        "expected_fact": "14 hours",
        "topic_terms": ["TrailPro 600"],
    }
    summary = capture(IMAGE, site, tmp_path / "out", [goal])
    assert summary["broken_link_count"] == 2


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


@browser
def test_placeholder_href_and_javascript_links_are_clicked_and_explored(tmp_path: Path) -> None:
    site = tmp_path / "project"
    site.mkdir()
    (site / "index.html").write_text(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'></head><body>"
        "<nav><a href='#'>Home</a></nav>"
        "<main><h1>Trail Gear</h1>"
        "<a href='#' id='spec'>TrailPro Specs</a> "
        "<a href='#!' id='war'>Warranty Info</a> "
        "<a href='javascript:void(0)' id='faq'>FAQ</a>"
        "<div id='out'></div></main>"
        "<script>"
        "spec.onclick = e => { e.preventDefault(); out.innerHTML = '<h2>TrailPro 600</h2>"
        "<table><tr><td>14 hours</td></tr></table>'; };"
        "war.onclick = e => { e.preventDefault(); out.innerHTML = '<h2>Warranty</h2>"
        "<p>Covered for 5 years.</p>'; };"
        "faq.onclick = () => { out.innerHTML = '<h2>FAQ</h2><p>Ships daily.</p>'; };"
        "</script></body></html>"
    )
    summary = capture(IMAGE, site, tmp_path / "out")
    metrics = cast(dict[str, float], summary["metrics"])
    assert metrics["reachability"] == 1.0 and metrics["site_health"] == 1.0
    assert summary["broken_link_count"] == 0
    assert cast(int, summary["states_crawled"]) >= 4


@browser
def test_hash_routed_spa_and_fragment_tabs_are_explored(tmp_path: Path) -> None:
    site = tmp_path / "project"
    site.mkdir()
    (site / "index.html").write_text(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'></head><body>"
        "<nav><a href='#/home'>Home</a> <a href='#/lighting'>Lighting</a> <a href='#/warranty'>Warranty</a></nav>"
        "<main id='app'><h1>Trail Gear</h1><p>Welcome.</p></main>"
        "<script>"
        "function render() {"
        "  const h = location.hash || '#/home';"
        "  if (h === '#/lighting') {"
        "    app.innerHTML = '<h1>Lighting</h1>"
        '<a href="#tab-specs" id="ts">Specs Tab</a> <a href="#tab-care" id="tc">Care Tab</a>'
        "';"
        "    ts.onclick = e => { e.preventDefault(); location.hash = '#tab-specs'; };"
        "    tc.onclick = e => { e.preventDefault(); location.hash = '#tab-care'; };"
        "  } else if (h === '#tab-specs') {"
        "    app.innerHTML = '<h1>TrailPro 600</h1><table><tr><td>14 hours</td></tr></table>';"
        "  } else if (h === '#tab-care') {"
        "    app.innerHTML = '<h1>Care</h1><p>Keep dry.</p>';"
        "  } else if (h === '#/warranty') {"
        "    app.innerHTML = '<h1>Warranty</h1><p>Manufacturing defects covered for 5 years.</p>';"
        "  } else {"
        "    app.innerHTML = '<h1>Trail Gear</h1><p>Welcome.</p>';"
        "  }"
        "}"
        "window.addEventListener('hashchange', render); render();"
        "</script></body></html>"
    )
    summary = capture(IMAGE, site, tmp_path / "out")
    metrics = cast(dict[str, float], summary["metrics"])
    assert metrics["reachability"] == 1.0 and metrics["site_health"] == 1.0
    assert summary["broken_link_count"] == 0
    assert cast(int, summary["states_crawled"]) >= 5


@browser
def test_probe_search_skips_hidden_mobile_input_before_visible_input(tmp_path: Path) -> None:
    search = (
        "<div style='display:none'><input type='search' id='mobile-q' placeholder='Search'></div>"
        "<input type='search' id='desktop-q' placeholder='Search'><ul id='r'></ul>"
        "<script>document.getElementById('desktop-q').oninput = () => {"
        " r.innerHTML = '<li>Result: TrailPro 600 Headlamp</li>'; };</script>"
    )
    summary = capture(IMAGE, build_clean_site(tmp_path / "project", home=search), tmp_path / "out")
    assert summary["search_probe"] == {"present": True, "works": True}


@browser
def test_pushstate_query_view_that_does_not_reload_is_not_explored(tmp_path: Path) -> None:
    site = tmp_path / "project"
    site.mkdir()
    (site / "index.html").write_text(
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'></head><body>"
        "<nav><a href='index.html'>Home</a></nav>"
        "<main><h1>Home</h1><button id='team'>Our team</button></main>"
        "<script>team.onclick = () => {"
        " history.pushState({}, '', '?view=team');"
        " document.querySelector('main').innerHTML = '<h1>Team</h1><button>Founders</button>'; };</script>"
        "</body></html>"
    )
    summary = capture(IMAGE, site, tmp_path / "out")
    assert summary["broken_link_count"] == 0 and summary["broken_asset_count"] == 0
    assert cast(dict[str, float], summary["metrics"])["site_health"] == 1.0
    assert summary["states_crawled"] == 2 and summary["edges_discovered"] == 3


COUNTER = """<p id=cart>Cart</p><script>
const n = () => +(localStorage.n || 0);
const show = () => { cart.textContent = n() ? `Cart (${n()})` : 'Cart'; };
show();
document.querySelectorAll('.add').forEach(b => b.onclick = () => { localStorage.n = n() + 1; show(); });
</script>"""
DIALOG = """<p id=cart></p>
<div id=added style="display:none;position:fixed;inset:0;background:#fff">
<h2>Added</h2><button id=go>Continue shopping</button></div>
<script>
const items = () => JSON.parse(localStorage.items || '[]');
const show = () => { cart.textContent = `Cart (${items().length}) ${[...new Set(items())].join(', ')}`; };
show();
document.querySelectorAll('.add').forEach(b => b.onclick = () => {
  localStorage.items = JSON.stringify([...items(), b.closest('article').querySelector('h2').textContent]);
  show(); b.textContent = 'In cart, add another'; added.style.display = 'block';
});
go.onclick = () => { added.style.display = 'none'; };
</script>"""
NAMES = """<p id=cart></p><script>
const items = () => JSON.parse(localStorage.items || '[]');
const show = () => { cart.textContent = `Cart (${items().length}) ${[...new Set(items())].join(', ')}`; };
show();
document.querySelectorAll('.add').forEach(b => b.onclick = () => {
  localStorage.items = JSON.stringify([...items(), b.closest('div').querySelector('h2').textContent]);
  show();
});
</script>"""
# Each addition lists the lamp's name once more, so only the count tells the screens apart.
REPEATED = NAMES.replace("[...new Set(items())]", "items()").replace("closest('div')", "closest('article')")


def build_shop(root: Path, cart: str, card: str = "article", count: int = 8) -> Path:
    """A lamp shop whose product pages are linked from the landing page; lamp 5 states its runtime."""
    root.mkdir()

    def article(i: int) -> str:
        return (
            f"<{card}><h2>Lamp {i}</h2><p><a href='lamp-{i}.html'>View lamp {i}</a></p>"
            f"<button class=add>Add to cart</button></{card}>"
        )

    (root / "index.html").write_text(f"<!doctype html><h1>Shop</h1>{''.join(article(i) for i in range(count))}{cart}")
    for i in range(count):
        spec = "<p>Runtime 14 hours</p>" if i == 5 else ""
        (root / f"lamp-{i}.html").write_text(f"<!doctype html><h1>Lamp {i} details</h1>{spec}{article(i)}{cart}")
    return root


@browser
@pytest.mark.parametrize(
    ("cart", "card"),
    [(COUNTER, "article"), (DIALOG, "article"), (NAMES, "div"), (REPEATED, "article")],
    ids=["count", "names-and-dialog", "names-on-cards-without-headings", "repeated-names"],
)
def test_filling_a_cart_does_not_use_up_the_crawl(tmp_path: Path, cart: str, card: str) -> None:
    summary = capture(IMAGE, build_shop(tmp_path / "shop", cart, card), tmp_path / "out")
    assert summary["crawl_limit"] is None


@browser
def test_a_goal_missing_from_a_shop_with_a_cart_raises_no_alert(tmp_path: Path) -> None:
    goals: list[dict[str, object]] = [
        {"id": "runtime", "goal": "Find the runtime.", "expected_fact": "14 hours", "topic_terms": ["Lamp 5"]},
        {"id": "absent", "goal": "Find the warranty.", "expected_fact": "99 years", "topic_terms": ["Lamp 5"]},
    ]
    summary = capture(IMAGE, build_shop(tmp_path / "shop", COUNTER), tmp_path / "out", goals)
    runtime, absent = cast(list[dict[str, object]], summary["goal_outcomes"])
    assert summary["crawl_limit"] is None
    assert runtime["min_depth"] == 1 and absent["reachable"] is False


@browser
def test_a_dialog_covering_the_page_after_each_add_does_not_use_up_the_crawl(tmp_path: Path) -> None:
    # Products below the fold stay listed under the dialog; each of their clicks would wait two seconds.
    goal: dict[str, object] = {
        "id": "shop",
        "goal": "Find the shop.",
        "expected_fact": "Lamp 0",
        "topic_terms": ["Shop"],
    }
    summary = capture(IMAGE, build_shop(tmp_path / "shop", DIALOG, count=16), tmp_path / "out", [goal])
    assert summary["crawl_limit"] is None


def one_page(tmp_path: Path, body: str, fact: str) -> dict[str, object]:
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>TrailPro 600</h1>{body}")
    goal: dict[str, object] = {
        "id": "runtime",
        "goal": "Find the runtime.",
        "expected_fact": fact,
        "topic_terms": ["TrailPro 600"],
    }
    return cast(list[dict[str, object]], capture(IMAGE, site, tmp_path / "out", [goal])["goal_outcomes"])[0]


@browser
def test_details_shown_by_load_more_are_found(tmp_path: Path) -> None:
    body = """<div id=list></div><button id=more>Load more</button><script>
let shown = 6;
const draw = () => {
  list.innerHTML = Array.from({length: shown}, (_, i) =>
    `<div><p>Lamp ${i}</p><button onclick="details(${i})">View details</button></div>`).join('');
  more.hidden = shown >= 24;
};
const details = i => { list.innerHTML = `<p>Lamp ${i} runtime ${10 + i} hours</p>`; more.hidden = true; };
more.onclick = () => { shown += 6; draw(); };
draw();
</script>"""
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>Lamps</h1>{body}")
    goal: dict[str, object] = {
        "id": "runtime",
        "goal": "Find the runtime of lamp 23.",
        "expected_fact": "33 hours",
        "topic_terms": ["Lamp 23"],
    }
    outcome = cast(list[dict[str, object]], capture(IMAGE, site, tmp_path / "out", [goal])["goal_outcomes"])[0]
    assert outcome["reachable"] is True and outcome["min_depth"] == 4


@browser
def test_a_next_button_is_pressed_repeatedly(tmp_path: Path) -> None:
    body = """<p id=view>Overview</p><button onclick="view.textContent = pages[++i % 4]">Next</button>
<script>let i = 0; const pages = ['Overview', 'Weight and size', 'Beam', 'Runtime 14 hours'];</script>"""
    assert one_page(tmp_path, body, "14 hours")["min_depth"] == 3


@browser
def test_a_screen_that_differs_only_in_a_number_is_kept(tmp_path: Path) -> None:
    body = (
        """<p id=view>Runtime 14 hours</p><button onclick="view.textContent = 'Runtime 9 hours'">High mode</button>"""
    )
    assert one_page(tmp_path, body, "9 hours")["min_depth"] == 1


@browser
def test_choice_then_an_apply_button_that_was_always_there_is_found(tmp_path: Path) -> None:
    body = """<p id=mode></p><p id=view>Overview</p>
<button onclick="pick('Low')">Low</button><button onclick="pick('High')">High</button>
<button onclick="apply()">Apply</button>
<script>
let choice = '';
const pick = c => { choice = c; mode.textContent = `Mode: ${c} selected`; };
const apply = () => { if (choice === 'High') view.textContent = 'Runtime 14 hours'; };
</script>"""
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>TrailPro 600</h1>{body}")
    goal: dict[str, object] = {
        "id": "runtime",
        "goal": "Find the runtime.",
        "expected_fact": "14 hours",
        "topic_terms": ["TrailPro 600"],
    }
    summary = capture(IMAGE, site, tmp_path / "out", [goal])
    outcome = cast(list[dict[str, object]], summary["goal_outcomes"])[0]
    assert outcome["min_depth"] == 2 and summary["crawl_limit"] is None


@browser
def test_a_shorter_way_behind_a_skipped_apply_button_is_found(tmp_path: Path) -> None:
    # "Specs", "Details" and "Runtime" reach the goal in three clicks without a skipped control; "High" and the
    # "Apply" button it leaves in place reach it in two.
    body = """<p id=mode></p><div id=view>Overview</div>
<button onclick="pick('Low')">Low</button><button onclick="pick('High')">High</button>
<button onclick="apply()">Apply</button><button onclick="specs()">Specs</button>
<script>
let choice = '';
const pick = c => { choice = c; mode.textContent = `${c} selected`; };
const apply = () => { if (choice === 'High') view.textContent = 'Runtime 14 hours'; };
const specs = () => { view.innerHTML = '<button onclick="details()">Details</button>'; };
const details = () => { view.innerHTML = '<button onclick="runtime()">Runtime</button>'; };
const runtime = () => { view.textContent = 'Runtime 14 hours'; };
</script>"""
    assert one_page(tmp_path, body, "14 hours")["min_depth"] == 2


@browser
def test_a_broken_details_page_on_a_second_catalog_page_is_found(tmp_path: Path) -> None:
    # Both pages show their "View details" buttons in the same places, without headings or links.
    body = """<div id=list></div><button id=next>Next page</button><script>
const pages = [['Amber', 'Birch'], ['Cedar', 'Dune']];
const draw = p => {
  list.innerHTML = pages[p].map(name => `<div><p>${name} lamp</p>
<button onclick="location.href = '${name.toLowerCase()}.html'">View details</button></div>`).join('');
};
next.onclick = () => draw(1);
draw(0);
</script>"""
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>Lamps</h1>{body}")
    for name in ("amber", "birch", "cedar"):
        (site / f"{name}.html").write_text(f"<!doctype html><h1>{name} lamp</h1>")
    # A goal the landing page shows leaves no reason for a second pass.
    goal: dict[str, object] = {
        "id": "amber",
        "goal": "Find a lamp.",
        "expected_fact": "Amber",
        "topic_terms": ["Lamps"],
    }
    summary = capture(IMAGE, site, tmp_path / "out", [goal])
    assert summary["broken_link_count"] == 1 and summary["crawl_limit"] is None


@browser
def test_an_accordion_on_another_page_leaves_the_second_pass_to_an_apply_button(tmp_path: Path) -> None:
    # Opening the questions two at a time would take every press of the second pass before the shop had its turn.
    questions = "".join(f"<details><summary>Question {chr(65 + i)}</summary><p>Answer</p></details>" for i in range(8))
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>Acme</h1><a href='shop.html'>Shop</a>{questions}")
    (site / "shop.html").write_text("""<!doctype html><h1>Find a tent</h1>
<button onclick="pick('winter')">Winter</button><button onclick="pick('summer')">Summer</button>
<button onclick="apply()">Apply</button><p id=sel></p><div id=out></div><script>
let season = null;
const pick = s => { season = s; sel.textContent = `Chosen season: ${s}`; };
const apply = () => { out.textContent = season ? `The ${season} tent weighs 2.4 kg.` : 'Choose a season first.'; };
</script>""")
    goal: dict[str, object] = {
        "id": "tent",
        "goal": "Find the tent.",
        "expected_fact": "weighs 2.4 kg",
        "topic_terms": ["tent"],
    }
    summary = capture(IMAGE, site, tmp_path / "out", [goal])
    outcome = cast(list[dict[str, object]], summary["goal_outcomes"])[0]
    assert outcome["min_depth"] == 3 and summary["crawl_limit"] is None


OVERLAY = "<div id=busy style='position:fixed;inset:0;background:#fff'>Loading</div>"
SHOW_RUNTIME = (
    "<div style='margin-top:1200px'><button onclick=\"view.textContent = 'Runtime 14 hours'\">Runtime</button></div>"
)


@browser
@pytest.mark.parametrize(
    ("body", "depth"),
    [
        (
            f"<p id=view>Overview</p>{SHOW_RUNTIME}{OVERLAY}<script>setTimeout(() => busy.remove(), 1000)</script>",
            1,
        ),
        (
            """<p id=view>Overview</p><button onclick="open_()">Options</button><div id=more></div><script>
const open_ = () => {
  more.innerHTML = `<div style='margin-top:1200px'><button onclick="view.textContent = 'Colour red'">Colour</button>
<button onclick="view.textContent = 'Runtime 14 hours'">Runtime</button></div>`;
  busy.hidden = false;
  setTimeout(() => { busy.hidden = true; }, 1000);
};
</script><div id=busy hidden style='position:fixed;inset:0;background:#fff'>Busy</div>""",
            2,
        ),
    ],
    ids=["on-load", "after-a-click"],
)
def test_controls_under_an_overlay_that_goes_away_are_clicked(tmp_path: Path, body: str, depth: int) -> None:
    outcome = one_page(tmp_path, body, "14 hours")
    assert outcome["reachable"] is True and outcome["min_depth"] == depth


@browser
def test_a_control_clear_of_a_fixed_bar_is_clicked_after_a_covered_one(tmp_path: Path) -> None:
    body = (
        "<p id=view>Overview</p><div style='position:relative;margin-top:1200px'><a href='about.html'>About us</a>"
        "<div style='position:absolute;inset:0;background:#fff'></div></div>"
        f"{SHOW_RUNTIME}<div style='height:1200px'></div>"
        "<div style='position:fixed;bottom:0;left:0;right:0;height:200px;background:#eee'>Free shipping</div>"
    )
    assert one_page(tmp_path, body, "14 hours")["min_depth"] == 1


@browser
def test_a_link_whose_first_line_is_clear_of_a_fixed_bar_is_clicked_after_a_covered_one(tmp_path: Path) -> None:
    # At the end of the page the link's middle stays under the bar, while Playwright clicks its first line.
    body = (
        "<style>body{margin:0}</style><p id=view>Overview</p>"
        "<div style='position:relative;margin-top:1200px'><a href='about.html'>About us</a>"
        "<div style='position:absolute;inset:0;background:#fff'></div></div><div style='height:1200px'></div>"
        "<p style='width:90px;margin:0'><a href='runtime.html'>Read the full runtime table</a></p>"
        "<div style='position:fixed;bottom:0;left:0;right:0;height:25px;background:#eee'>Free shipping</div>"
    )
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text(f"<!doctype html><h1>TrailPro 600</h1>{body}")
    (site / "runtime.html").write_text("<!doctype html><h1>TrailPro 600</h1><p>Runtime 14 hours</p>")
    goal: dict[str, object] = {
        "id": "runtime",
        "goal": "Find the runtime.",
        "expected_fact": "14 hours",
        "topic_terms": ["TrailPro 600"],
    }
    outcome = cast(list[dict[str, object]], capture(IMAGE, site, tmp_path / "out", [goal])["goal_outcomes"])[0]
    assert outcome["reachable"] is True and outcome["min_depth"] == 1
