#!/usr/local/bin/python3
"""Crawl a submitted static site in an isolated world and report wayfinding-v1 metrics.

Reads the frozen goals JSON array from stdin and runs in the networkless application sandbox.
Exit status 0 means the audit ran, whatever it found; any other status is a judge-side failure.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import http.server
import json
import math
import os
import re
import sys
import threading
import time
import zlib
from collections import Counter, deque
from collections.abc import Collection, Mapping, Sequence
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import NamedTuple, Protocol, cast
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Browser, BrowserContext, Error, Page, Playwright, Request, Response, sync_playwright

ROUTINE = "wayfinding-v1"
SUBMISSION = Path("/submission")
OUTPUT = Path("/tmp/wayfinding")
DEFINITION = json.loads((Path(__file__).with_name("wayfinding") / f"{ROUTINE}.json").read_text())
LIMITS = cast(dict[str, float], DEFINITION["limits"])
DESKTOP, MOBILE = (
    cast(tuple[int, int], tuple(cast(dict[str, list[int]], DEFINITION["viewports"])[name]))
    for name in ("desktop", "mobile")
)
SKIPPED = {"node_modules"}
ARGS = ["--font-render-hinting=none", "--disable-lcd-text", "--hide-scrollbars"]
# The executor captures 16 KiB of stdout; the judge retains the uncompressed detail in a one-MiB record.
SUMMARY_LIMIT = 16_000
DETAIL_LIMIT = 512 * 1024
DETAIL = ("states", "goal_outcomes")

EXTRACT_TEMPLATE = """(() => {
  const LIMITS = __LIMITS__;
  const parseRgba = (str) => {
    const m = /rgba?\\(([^)]+)\\)/.exec(str || '');
    if (!m) return null;
    const parts = m[1].split(',').map(s => parseFloat(s.trim()));
    return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 };
  };
  const bgFor = (el) => {
    for (let e = el; e; e = e.parentElement) {
      const c = parseRgba(getComputedStyle(e).backgroundColor);
      if (c && c.a > 0.1) return c;
    }
    return { r: 255, g: 255, b: 255, a: 1 };
  };
  const legibleColor = (el) => {
    const fg = parseRgba(getComputedStyle(el).color);
    const bg = bgFor(el);
    if (!fg || !bg) return true;
    return Math.hypot(fg.r - bg.r, fg.g - bg.g, fg.b - bg.b) >= LIMITS.min_color_distance;
  };
  const clipRect = (el) => {
    const clip = { left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity };
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.display === 'none' || s.visibility === 'hidden' || Number(s.opacity) <= 0.05) return null;
      if (e !== document.body && (s.overflowX !== 'visible' || s.overflowY !== 'visible')) {
        const r = e.getBoundingClientRect();
        clip.left = Math.max(clip.left, r.left);
        clip.top = Math.max(clip.top, r.top);
        clip.right = Math.min(clip.right, r.right);
        clip.bottom = Math.min(clip.bottom, r.bottom);
      }
    }
    return clip;
  };
  const shown = (el) => {
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    if (parseFloat(s.fontSize) < LIMITS.min_font_px) return false;
    const clip = clipRect(el);
    if (!clip) return false;
    const w = Math.min(r.right, clip.right) - Math.max(r.left, clip.left);
    const h = Math.min(r.bottom, clip.bottom) - Math.max(r.top, clip.top);
    if (w < 2 || h < 2) return false;
    if (r.right + window.scrollX <= 0 || r.bottom + window.scrollY <= 0) return false;
    return legibleColor(el);
  };

  const headings = [...document.querySelectorAll('h1,h2,h3')]
    .filter(shown)
    .map(h => (h.innerText || '').replace(/\\s+/g, ' ').trim())
    .filter(Boolean);

  const blocks = [];
  const textSeen = new Set();
  const structuredTags = new Set(['TR', 'TD', 'TH', 'LI', 'DT', 'DD']);
  const targets = document.body
    ? document.body.querySelectorAll('h1,h2,h3,h4,p,li,tr,td,th,dt,dd,div,section,article,summary')
    : [];
  for (const el of targets) {
    if (!shown(el)) continue;
    const hasChildBlock = [...el.children].some(c => ['DIV', 'SECTION', 'ARTICLE', 'TABLE', 'UL'].includes(c.tagName));
    if (hasChildBlock && el.tagName !== 'TR') continue;
    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
    if (!t || textSeen.has(t)) continue;
    textSeen.add(t);
    const r = el.getBoundingClientRect();
    const isStructured = headings.length > 0 && (
      structuredTags.has(el.tagName) || t.length < LIMITS.structured_max_chars
    );
    blocks.push({ text: t, y: Math.round(r.top + window.scrollY), structured: isStructured });
  }
  const visibleText = blocks.map(b => b.text).join('\\n');

  const navEls = [...document.querySelectorAll('nav, [role="navigation"]')].filter(shown);
  const toggleEls = [...document.querySelectorAll(
    'button[aria-label*="menu" i], button[aria-controls][aria-expanded], [aria-haspopup]'
  )].filter(shown);
  const aboveCheck = (el) => {
    const r = el.getBoundingClientRect();
    return r.top < window.innerHeight && r.bottom > 0;
  };
  const navAboveFold = navEls.some(aboveCheck) || toggleEls.some(aboveCheck);

  const allControls = [...document.querySelectorAll('a[href], button, [role="button"], [role="tab"], summary')];
  const controls = [];
  let visibleDirectNav = 0;
  for (let idx = 0; idx < allControls.length; idx++) {
    const el = allControls[idx];
    const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!shown(el) || !label || el.matches(':disabled') || el.closest('[aria-disabled="true"]')) continue;
    const r = el.getBoundingClientRect();
    if (r.top >= 0 && r.bottom <= window.innerHeight && r.left >= 0 && r.right <= window.innerWidth) {
      const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
      if (top && !el.contains(top) && !top.contains(el)) continue;
    }
    const inNav = Boolean(el.closest('nav, [role="navigation"]'));
    let parentHeading = '';
    const card = el.closest('article, section, .card, li, details');
    if (card) {
      const h = card.querySelector('h1, h2, h3, h4');
      if (h && shown(h)) parentHeading = (h.innerText || '').replace(/\\s+/g, ' ').trim();
    }
    const href = el.tagName === 'A' ? (el.getAttribute('href') || '') : '';
    const isTabOrSummary = el.tagName === 'SUMMARY' || el.getAttribute('role') === 'tab';
    const toggleSelector = (
      'button[aria-label*="menu" i], [aria-haspopup], header button[aria-controls], nav button[aria-controls]'
    );
    const isMenuToggle = !isTabOrSummary && Boolean(el.matches(toggleSelector));
    const aboveFold = (r.top + window.scrollY) < window.innerHeight;
    const isSelfHome = /^home$/i.test(label) || href === 'index.html' || href === '#home' || href === '/';
    const isBrandLink = Boolean(el.classList.contains('brand'));
    if (aboveFold && !isMenuToggle && !isSelfHome && !isBrandLink && (inNav || el.closest('main, [role="main"]'))) {
      visibleDirectNav++;
    }
    controls.push({
      dom_index: idx,
      tag: el.tagName,
      label: label.slice(0, LIMITS.max_label_chars),
      href,
      in_nav: inNav,
      is_menu_toggle: isMenuToggle,
      above_fold: aboveFold,
      y: Math.round(r.top + window.scrollY),
      parent_heading: parentHeading.slice(0, LIMITS.max_heading_chars),
    });
  }

  const searchSelector = 'input[type="search"], input[name*="search" i], input[id*="search" i], '
    + 'input[placeholder*="search" i]';
  const allSearch = [...document.querySelectorAll(searchSelector)];
  let searchDomIndex = null;
  for (let i = 0; i < allSearch.length; i++) {
    if (shown(allSearch[i])) {
      searchDomIndex = i;
      break;
    }
  }

  return {
    url: location.href,
    overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
    nav_above_fold: navAboveFold,
    visible_direct_nav: visibleDirectNav,
    headings: headings.slice(0, 12).map(h => h.slice(0, LIMITS.max_heading_chars)),
    blocks,
    visible_text: visibleText,
    controls,
    has_search: searchDomIndex !== null,
    search_dom_index: searchDomIndex,
    modal_open: [...document.querySelectorAll('[role="dialog"], dialog[open]')].some(shown),
    expanded_count: [...document.querySelectorAll('[aria-expanded="true"], details[open]')].length,
  };
})()"""

MOBILE_NAV_JS = """(() => {
  const shown = (el) => {
    const s = getComputedStyle(el);
    const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && Number(s.opacity) > 0.05
      && r.width > 1 && r.height > 1;
  };
  const sel = 'nav, [role="navigation"], button[aria-label*="menu" i], button[aria-controls][aria-expanded]';
  const nav = [...document.querySelectorAll(sel)].filter(shown);
  const above = nav.some(el => {
    const r = el.getBoundingClientRect();
    return r.top < window.innerHeight && r.bottom > 0;
  });
  return {
    overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
    nav_above_fold: above,
  };
})()"""

EXTRACT_JS = EXTRACT_TEMPLATE.replace("__LIMITS__", json.dumps(LIMITS, sort_keys=True), 1)
CONTROL_LOCATOR = "a[href], button, [role='button'], [role='tab'], summary"
# Whether another element is on top of control __INDEX__, also once it is scrolled to the middle of the viewport.
# Each line of a control that wraps is a box of its own, any of which a click can hit.
COVERED_TEMPLATE = """(() => {
  const el = document.querySelectorAll(__LOCATOR__)[__INDEX__];
  const covered = () => [...el.getClientRects()].filter(r => r.width >= 1 && r.height >= 1).every(r => {
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return Boolean(top && !el.contains(top) && !top.contains(el));
  });
  if (!el || !covered()) return false;
  el.scrollIntoView({block: 'center', behavior: 'instant'});
  return covered();
})()""".replace("__LOCATOR__", json.dumps(CONTROL_LOCATOR), 1)
SEARCH_LOCATOR = 'input[type="search"], input[name*="search" i], input[id*="search" i], input[placeholder*="search" i]'
DIGITS = re.compile(r"\d+")
WORD = re.compile(r"[^\W\d_]+")


def site_root(root: Path) -> Path | None:
    """The site's directory by the fixed rule: root index.html, else the single shallowest one."""
    if (root / "index.html").is_file():
        return root
    found: list[tuple[int, str, Path]] = []
    for path in root.rglob("index.html"):
        parts = path.relative_to(root).parts
        if path.is_file() and not any(part.startswith(".") or part in SKIPPED for part in parts[:-1]):
            found.append((len(parts), path.parent.as_posix(), path.parent))
    found.sort()
    shallowest = [entry for entry in found if entry[0] == found[0][0]] if found else []
    return shallowest[0][2] if len(shallowest) == 1 else None


class Quiet(http.server.SimpleHTTPRequestHandler):
    """Serve files without access logging."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - base class parameter name
        pass


class Session(Protocol):
    """The part of Playwright's CDP session used here."""

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]: ...

    def detach(self) -> None: ...


def isolated(page: Page, expression: str) -> object:
    """Evaluate in a JavaScript world of our own, so page scripts cannot redefine DOM queries.

    Raises:
        RuntimeError: An expression failed.
    """
    # Each session is detached after use: sessions left open slow every later page load and hold memory.
    session = cast(Session, page.context.new_cdp_session(page))
    try:
        tree = cast(dict[str, dict[str, dict[str, str]]], session.send("Page.getFrameTree"))
        frame = tree["frameTree"]["frame"]["id"]
        world = session.send("Page.createIsolatedWorld", {"frameId": frame, "worldName": ROUTINE})
        result = cast(
            dict[str, dict[str, object]],
            session.send(
                "Runtime.evaluate",
                {
                    "expression": expression,
                    "contextId": world["executionContextId"],
                    "returnByValue": True,
                    "awaitPromise": True,
                },
            ),
        )
    finally:
        session.detach()
    if "exceptionDetails" in result:
        raise RuntimeError(f"Measurement failed: {result['exceptionDetails'].get('text')}")
    return result["result"].get("value")


def launch_browser(playwright: Playwright, executable_path: Path | None = None) -> Browser:
    """Launch headless Chromium, honoring an optional test executable override."""
    env_exec = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    chosen = executable_path or (Path(env_exec) if env_exec else None)
    if chosen is not None:
        return playwright.chromium.launch(executable_path=str(chosen), args=ARGS)
    return playwright.chromium.launch(args=ARGS)


def normalize(text: str) -> str:
    """Normalize whitespace and case for matching rendered facts."""
    return re.sub(r"\s+", " ", text.lower()).strip()


def screen_scan_cost(option_count: int) -> float:
    """Linear scan cost plus quadratic menu-overload penalty above the working-memory threshold."""
    divisor = LIMITS["scan_divisor"]
    overload = max(0, option_count - int(LIMITS["scan_overload_start"]))
    return option_count / divisor + (overload / divisor) ** 2


class LinkTarget(NamedTuple):
    """Classified destination of a control's href attribute."""

    url: str
    is_static: bool
    is_fragment: bool


def classify_href(base_url: str, href: str) -> LinkTarget:
    """Resolve a control href against base_url, treating empty/#/#! /javascript: as interactive."""
    raw = href.strip()
    if raw in ("", "#", "#!") or raw.lower().startswith("javascript:"):
        return LinkTarget("", False, False)
    resolved = urljoin(base_url, raw)
    is_fragment = raw.startswith("#")
    return LinkTarget(resolved, not is_fragment, is_fragment)


def unique_candidates(info: Mapping[str, object]) -> list[list[str]]:
    """Return deduplicated [label, parent_heading] candidate pairs for a screen."""
    seen: set[tuple[str, str]] = set()
    deduped: list[list[str]] = []
    for ctrl in cast(list[dict[str, object]], info["controls"]):
        key = (str(ctrl["label"]), str(ctrl["parent_heading"]))
        if key not in seen:
            seen.add(key)
            deduped.append([key[0], key[1]])
    return deduped


class GoalText(NamedTuple):
    """A goal's expected fact and topic terms, normalized for matching rendered text."""

    fact: str
    terms: tuple[str, ...]

    @classmethod
    def of(cls, goal: Mapping[str, object]) -> GoalText:
        """The normalized text of one frozen goal."""
        return cls(
            normalize(str(goal["expected_fact"])),
            tuple(normalize(str(t)) for t in cast(list[object], goal["topic_terms"])),
        )

    def shown_on(self, info: Mapping[str, object]) -> bool:
        """Whether a screen shows the fact together with at least one topic term."""
        text = normalize(str(info["visible_text"]))
        return self.fact in text and any(term in text for term in self.terms)


class ControlKey(NamedTuple):
    """A control as a visitor recognises it on another screen, ignoring numbers in its label.

    `nth` tells equal controls of one screen apart by their order.
    """

    tag: str
    label: str
    parent_heading: str
    href: str
    nth: int = 0


def control_key(ctrl: Mapping[str, object]) -> ControlKey:
    """The recognisable identity of one extracted control, without its order among equal ones."""
    label = DIGITS.sub("#", str(ctrl["label"]))
    return ControlKey(str(ctrl["tag"]), label, str(ctrl["parent_heading"]), str(ctrl["href"]))


def control_keys(info: Mapping[str, object]) -> list[ControlKey]:
    """The key of each control of a screen in order, counting equal controls."""
    seen: Counter[ControlKey] = Counter()
    keys: list[ControlKey] = []
    for ctrl in cast(list[dict[str, object]], info["controls"]):
        key = control_key(ctrl)
        keys.append(key._replace(nth=seen[key]))
        seen[key] += 1
    return keys


class Step(NamedTuple):
    """An earlier screen of the same page, the control clicked on it and those that could not be clicked there."""

    info: Mapping[str, object]
    clicked: ControlKey
    failed: AbstractSet[ControlKey]


def words(info: Mapping[str, object]) -> frozenset[str]:
    """The words of a screen's visible text, without numbers and case."""
    return frozenset(WORD.findall(str(info["visible_text"]).lower()))


def tried_controls(history: Sequence[Step], info: Mapping[str, object]) -> set[ControlKey]:
    """Controls already tried on an earlier screen of this page whose other controls this screen still shows.

    Equal controls are told apart by their order, so the nth one is tried if the nth one was, while the check that
    the other controls are still shown counts them. An earlier screen whose words this screen both drops and adds
    to, as a next page of a catalog does, tries nothing here: its controls may now lead elsewhere. The control
    clicked last counts as untried when the text gained a word and the control kept its label, so "Next" and "Load
    more" keep working while "Add to cart" does not grow a cart forever by its count or by names already shown. A
    control that could not be clicked on an earlier screen, such as one under a dialog, is tried there only while
    the control clicked there is still shown, as when the same dialog is open again.
    """
    here = control_keys(info)
    counts = Counter(key._replace(nth=0) for key in here)
    here_words = words(info)
    tried: set[ControlKey] = set()
    for earlier, clicked, failed in history:
        earlier_words = words(earlier)
        if here_words - earlier_words and earlier_words - here_words:
            continue
        keys = set(control_keys(earlier))
        if Counter(key._replace(nth=0) for key in keys - {clicked}) <= counts:
            all_shown = Counter(key._replace(nth=0) for key in keys) <= counts
            tried |= keys if all_shown else keys - failed
    if history:
        last = history[-1]
        clicked = last.clicked._replace(nth=0)
        relabelled = counts[clicked] < sum(key._replace(nth=0) == clicked for key in control_keys(last.info))
        if here_words - words(last.info) and not relabelled:
            tried.discard(last.clicked)
    return tried


def state_fingerprint(info: Mapping[str, object]) -> str:
    """Deterministic fingerprint of URL path, headings, modal/expanded state, and visible text.

    A fragment alone is no new state: an anchor only scrolls, while a hash-routed view changes the text.
    """
    route = urlsplit(str(info["url"])).path
    headings = "|".join(cast(list[str], info["headings"])[:6])
    digest = hashlib.sha256(str(info["visible_text"]).encode("utf-8")).hexdigest()[:16]
    return f"{route}::{headings}::{info.get('modal_open')}::{info.get('expanded_count')}::{digest}"


def open_clean(page: Page, url: str) -> Response | None:
    """Open a URL with cookies and all site storage cleared."""
    try:
        page.evaluate("sessionStorage.clear()")
    except Error:
        pass  # the current document has no storage, such as an error page
    # Leaving the site first keeps its own unload handlers from storing anything again.
    page.goto("about:blank")
    session = cast(Session, page.context.new_cdp_session(page))
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    session.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
    # Chromium does not see the sandbox's memory limit, so left alone it collects garbage too late.
    session.send("HeapProfiler.collectGarbage")
    session.detach()
    return page.goto(url, wait_until="load", timeout=8000)


def restore_state(page: Page, state: Mapping[str, object]) -> bool:
    """Return to a state as a first-time visitor: open its URL without stored data and replay its clicks.

    Returns False when its page no longer loads or replays to a different state.
    """
    response = open_clean(page, str(state["anchor_url"]))
    if response is not None and response.status >= 400:
        return False
    page.wait_for_timeout(25)
    for act_kind, dom_idx in cast(list[tuple[str, int]], state["replay_actions"]):
        locator = page.locator(CONTROL_LOCATOR).nth(dom_idx)
        locator.scroll_into_view_if_needed(timeout=1500)
        if act_kind == "hover":
            locator.hover(timeout=1500)
        else:
            locator.click(timeout=1500)
        page.wait_for_timeout(30)
    return state_fingerprint(cast(dict[str, object], isolated(page, EXTRACT_JS))) == str(state["fingerprint"])


def covered(page: Page, dom_index: int) -> bool:
    """Whether another element covers a control; False when that cannot be measured."""
    try:
        return bool(isolated(page, COVERED_TEMPLATE.replace("__INDEX__", str(dom_index), 1)))
    except Error, RuntimeError:
        return False


def click_control_and_wait(page: Page, dom_index: int, is_link: bool, skip_covered: bool = False) -> bool:
    """Click a control and let page navigation or client-side updates settle.

    Returns False without clicking when `skip_covered` is set and the control is covered.
    """
    locator = page.locator(CONTROL_LOCATOR).nth(dom_index)
    locator.scroll_into_view_if_needed(timeout=1500)
    if skip_covered and covered(page, dom_index):
        return False
    locator.click(timeout=2000)
    if is_link:
        try:
            page.wait_for_load_state("load", timeout=1500)
        except Error:
            pass
    page.wait_for_timeout(35)
    return True


def probe_search(page: Page, probe_term: str) -> dict[str, object]:
    """Search the landing page for one task topic term, as typed and then with Enter, and wait for a visible result."""
    info = cast(dict[str, object], isolated(page, EXTRACT_JS))
    if info["search_dom_index"] is None:
        return {"present": False, "works": None}
    if not probe_term:
        return {"present": True, "works": True}
    before = str(info["visible_text"])
    inp = page.locator(SEARCH_LOCATOR).nth(cast(int, info["search_dom_index"]))

    def shows_result() -> bool:
        deadline = time.monotonic() + LIMITS["search_wait_ms"] / 1000
        while time.monotonic() < deadline:
            page.wait_for_timeout(100)
            try:
                after = str(cast(dict[str, object], isolated(page, EXTRACT_JS))["visible_text"])
            except Error, RuntimeError:
                continue  # a results page is still opening
            if after != before and probe_term.lower() in after.lower():
                return True
        return False

    try:
        inp.fill(probe_term, timeout=1500)
        if shows_result():
            return {"present": True, "works": True}
        inp.press("Enter", timeout=1500)
        return {"present": True, "works": shows_result()}
    except Error:
        return {"present": True, "works": False}


def printed_summary(summary: Mapping[str, object]) -> str:
    """Encode the summary for stdout, with the decision screens compressed to fit the executor's 16 KiB capture.

    Screens that still do not fit are left out, which the summary reports as the `output` limit.

    Raises:
        RuntimeError: Even the summary without screens exceeds the 16 KiB output bound.
    """

    def encoded(content: Mapping[str, object]) -> str | None:
        detail = json.dumps({key: content[key] for key in DETAIL}, sort_keys=True).encode()
        if len(detail) > DETAIL_LIMIT:
            return None
        rest = {key: value for key, value in content.items() if key not in DETAIL}
        line = json.dumps({**rest, "detail": base64.b64encode(zlib.compress(detail, 9)).decode()}, sort_keys=True)
        return line if len(line) <= SUMMARY_LIMIT else None

    line = encoded(summary)
    if line is None:
        # Steps stay, so that the judge scores their missing screens as misses.
        outcomes: list[dict[str, object]] = [
            {
                **goal,
                "steps": [
                    {"state_id": step["state_id"], "correct": ()}
                    for step in cast(list[dict[str, object]], goal["steps"])
                ],
            }
            for goal in cast(list[dict[str, object]], summary["goal_outcomes"])
        ]
        line = encoded({**summary, "states": {}, "goal_outcomes": outcomes, "crawl_limit": "output"})
    if line is None:
        raise RuntimeError("Wayfinding summary exceeds output bound")
    return line


def _new_context(browser: Browser, viewport: tuple[int, int]) -> BrowserContext:
    """Create an isolated deterministic browser context at the given viewport."""
    return browser.new_context(
        viewport={"width": viewport[0], "height": viewport[1]},
        locale="en-US",
        timezone_id="UTC",
        color_scheme="light",
        reduced_motion="reduce",
        service_workers="block",
    )


def audit(
    submission: Path = SUBMISSION,
    goals: Sequence[Mapping[str, object]] = (),
    output: Path = OUTPUT,
    executable_path: Path | None = None,
) -> dict[str, object]:
    """Crawl the submitted site against frozen goals and return a compact summary."""
    summary: dict[str, object] = {
        "routine": ROUTINE,
        "site": None,
        "rendered": False,
        "metrics": {
            "reachability": 0.0,
            "site_health": 0.0,
            "click_efficiency": 0.0,
            "on_page_efficiency": 0.0,
        },
        "states": {},
        "goal_outcomes": [],
    }
    root = site_root(submission)
    if root is None:
        return summary
    summary["site"] = (root / "index.html").relative_to(submission).as_posix()
    output.mkdir(parents=True, exist_ok=True)

    t0 = time.monotonic()
    max_states = int(LIMITS["max_states"])
    max_seconds = float(LIMITS["max_seconds"])
    max_second_pass_presses = int(LIMITS["max_second_pass_presses"])

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    start_url = origin + "/index.html"

    states: dict[str, dict[str, object]] = {}
    fp_to_id: dict[str, str] = {}
    # Both keyed by destination URL, or by control when it has none, so a link repeated on every page counts once.
    broken_links: dict[str, dict[str, object]] = {}
    checked_links: set[str] = set()
    # Failed responses other than page loads, keyed by path, so an asset used on every page counts once.
    broken_assets: dict[str, int] = {}
    failed_loads: list[str] = []
    edges: list[dict[str, object]] = []
    mobile_check: dict[str, object] = {"overflow": False, "nav_above_fold": False}
    search_probe: dict[str, object] = {"present": False, "works": None}
    status = 0

    try:
        with sync_playwright() as pw:
            browser = launch_browser(pw, executable_path)
            m_ctx = _new_context(browser, MOBILE)
            m_page = m_ctx.new_page()
            try:
                m_resp = m_page.goto(start_url, wait_until="load", timeout=8000)
                if m_resp is not None and m_resp.status == 200:
                    m_page.wait_for_timeout(60)
                    mobile_check = cast(dict[str, object], isolated(m_page, MOBILE_NAV_JS))
            except Error:
                pass
            m_ctx.close()

            ctx = _new_context(browser, DESKTOP)
            page = ctx.new_page()

            def page_load(request: Request) -> bool:
                return request.is_navigation_request() and request.frame == page.main_frame

            def on_response(response: Response) -> None:
                if response.status < 400:
                    return
                if page_load(response.request):
                    failed_loads.append(str(response.status))
                elif not response.url.endswith("/favicon.ico"):
                    broken_assets.setdefault(urlsplit(response.url).path[:100], response.status)

            def on_request_failed(request: Request) -> None:
                # An aborted load was superseded or became a download; the page did not fail.
                if page_load(request) and request.failure != "net::ERR_ABORTED":
                    failed_loads.append(str(request.failure))

            page.on("response", on_response)
            page.on("requestfailed", on_request_failed)
            try:
                resp = page.goto(start_url, wait_until="load", timeout=8000)
                status = resp.status if resp is not None else 0
            except Error:
                status = 0

            if status != 200:
                ctx.close()
                browser.close()
                summary["status"] = status
                (output / "audit.json").write_text(json.dumps({"summary": summary}, sort_keys=True))
                return summary

            page.wait_for_timeout(60)
            probe_term = ""
            if goals:
                terms = cast(Sequence[object], goals[0].get("topic_terms", ()))
                if terms:
                    probe_term = str(terms[0]).split()[0]
            search_probe = probe_search(page, probe_term)
            open_clean(page, start_url)
            page.wait_for_timeout(60)
            root_info = cast(dict[str, object], isolated(page, EXTRACT_JS))
            if not str(root_info["visible_text"]).strip() and not cast(list[object], root_info["controls"]):
                ctx.close()
                browser.close()
                summary["status"] = 200
                summary["blank"] = True
                (output / "audit.json").write_text(json.dumps({"summary": summary}, sort_keys=True))
                return summary

            root_id = "S0"
            root_fp = state_fingerprint(root_info)
            fp_to_id[root_fp] = root_id
            states[root_id] = {
                "state_id": root_id,
                "depth": 0,
                "url": root_info["url"],
                "anchor_url": root_info["url"],
                "fingerprint": root_fp,
                "replay_actions": [],
                "history": [],
                "failed": set(),
                "info": root_info,
            }

            queue: deque[str] = deque([root_id])
            # Controls skipped as already tried, pressed once the crawl is done if they may reach a goal sooner.
            deferred: deque[tuple[str, dict[str, object], ControlKey]] = deque()
            goal_texts = [GoalText.of(goal) for goal in goals]
            # The fewest clicks by which the crawl has shown each goal so far; None while it is missing.
            goal_depths: list[int | None] = [0 if text.shown_on(root_info) else None for text in goal_texts]
            seen_static_targets: dict[str, str] = {str(root_info["url"]): root_id}
            seen_nav_buttons: dict[tuple[str, str, str], str] = {}
            seen_menu_toggles: set[str] = set()
            second_pass = False
            second_pass_presses = 0
            # Second-pass presses by the page they start from, which take turns so that one page's toggles do not
            # use up the presses another page needs.
            page_presses: Counter[str] = Counter()
            # States where a click failed under a covering element; their other covered controls are skipped at once.
            covered_states: set[str] = set()
            stop: str | None = None

            def limit_reached() -> str | None:
                if len(states) >= max_states:
                    return "states"
                if time.monotonic() - t0 >= max_seconds:
                    return "seconds"
                if second_pass and second_pass_presses >= max_second_pass_presses:
                    return "second pass"
                return None

            def sooner(depth: int) -> bool:
                """Whether a click on a state at this depth could show some goal in fewer clicks than known."""
                return any(best is None or best > depth + 1 for best in goal_depths)

            def follow(sid: str, ctrl: dict[str, object], key: ControlKey, tried: Collection[ControlKey]) -> bool:
                """Record, defer or press one control of a state; False when the state's page no longer loads."""
                nonlocal second_pass_presses
                st = states[sid]
                s_info = cast(dict[str, object], st["info"])
                s_url = str(st["url"])
                s_depth = cast(int, st["depth"])
                href = str(ctrl["href"])
                link_target = classify_href(s_url, href)
                target_url = link_target.url
                if target_url and not target_url.startswith(origin):
                    return True
                is_static_url = link_target.is_static
                is_nav_memo = (
                    (not href or link_target.is_fragment) and bool(ctrl["in_nav"]) and not bool(ctrl["is_menu_toggle"])
                )
                edge_base = {
                    "from": sid,
                    "label": ctrl["label"],
                    "parent_heading": ctrl["parent_heading"],
                    "y": ctrl["y"],
                    "in_nav": bool(ctrl["in_nav"]),
                }
                if is_static_url and target_url in seen_static_targets:
                    edges.append({**edge_base, "to": seen_static_targets[target_url]})
                    return True
                if is_static_url and target_url in broken_links:
                    return True
                nav_key = (str(ctrl["tag"]), str(ctrl["label"]), href)
                if is_nav_memo and nav_key in seen_nav_buttons:
                    edges.append({**edge_base, "to": seen_nav_buttons[nav_key]})
                    return True
                if bool(ctrl["is_menu_toggle"]) and str(ctrl["label"]) in seen_menu_toggles and s_depth >= 1:
                    return True
                # Shared with the steps of this state's children, which are queued before they are processed.
                failed = cast(set[ControlKey], st["failed"])
                if key in tried:
                    deferred.append((sid, ctrl, key))
                    return True

                if second_pass:
                    second_pass_presses += 1
                    page_presses[str(st["anchor_url"])] += 1
                try:
                    if not restore_state(page, st):
                        return False
                except Error:
                    failed.add(key)
                    return True  # the site does not repeat its own behaviour, so this state cannot be tried further
                link = target_url or f"{sid}#{ctrl['dom_index']}"

                failed_loads.clear()
                dom_index = cast(int, ctrl["dom_index"])
                try:
                    if not click_control_and_wait(
                        page, dom_index, is_link=bool(href), skip_covered=sid in covered_states
                    ):
                        failed.add(key)
                        return True
                    if bool(ctrl["is_menu_toggle"]):
                        probe_after = cast(dict[str, object], isolated(page, EXTRACT_JS))
                        if state_fingerprint(probe_after) == state_fingerprint(s_info):
                            loc = page.locator(CONTROL_LOCATOR).nth(dom_index)
                            loc.hover(timeout=1500)
                            page.wait_for_timeout(40)
                            act_kind = "hover"
                        else:
                            act_kind = "click"
                    else:
                        act_kind = "click"
                except Error:
                    failed.add(key)
                    if sid not in covered_states and covered(page, dom_index):
                        covered_states.add(sid)
                    return True  # a control that cannot be clicked is not followed, but is no broken link

                checked_links.add(link)
                if failed_loads:
                    broken_links.setdefault(link, {"from": sid, "label": ctrl["label"], "load": failed_loads[0]})
                    return True

                child_info = cast(dict[str, object], isolated(page, EXTRACT_JS))
                child_fp = state_fingerprint(child_info)
                if child_fp in fp_to_id:
                    target_id = fp_to_id[child_fp]
                    if is_static_url:
                        seen_static_targets[target_url] = target_id
                    if is_nav_memo:
                        seen_nav_buttons[nav_key] = target_id
                    edges.append({**edge_base, "to": target_id})
                    return True

                if bool(ctrl["is_menu_toggle"]):
                    seen_menu_toggles.add(str(ctrl["label"]))

                target_id = f"S{len(states)}"
                fp_to_id[child_fp] = target_id
                child_url = str(child_info["url"])
                if is_static_url:
                    seen_static_targets[target_url] = target_id
                if is_nav_memo:
                    seen_nav_buttons[nav_key] = target_id
                if urlsplit(child_url)._replace(fragment="") != urlsplit(s_url)._replace(fragment=""):
                    seen_static_targets.setdefault(child_url, target_id)
                    anchor_url = child_url
                    replay_actions: list[tuple[str, int]] = []
                    history: list[Step] = []
                else:
                    anchor_url = str(st["anchor_url"])
                    replay_actions = [
                        *cast(list[tuple[str, int]], st["replay_actions"]),
                        (act_kind, cast(int, ctrl["dom_index"])),
                    ]
                    history = [*cast(list[Step], st["history"]), Step(s_info, key, failed)]

                states[target_id] = {
                    "state_id": target_id,
                    "depth": s_depth + 1,
                    "url": child_url,
                    "anchor_url": anchor_url,
                    "fingerprint": child_fp,
                    "replay_actions": replay_actions,
                    "history": history,
                    "failed": set(),
                    "info": child_info,
                }
                edges.append({**edge_base, "to": target_id})
                queue.append(target_id)
                for i, text in enumerate(goal_texts):
                    best = goal_depths[i]
                    if text.shown_on(child_info) and (best is None or best > s_depth + 1):
                        goal_depths[i] = s_depth + 1
                return True

            while stop is None:
                if queue:
                    sid = queue.popleft()
                    if second_pass and not sooner(cast(int, states[sid]["depth"])):
                        continue
                    s_info = cast(dict[str, object], states[sid]["info"])
                    tried = tried_controls(cast(list[Step], states[sid]["history"]), s_info)
                    for ctrl, key in zip(
                        cast(list[dict[str, object]], s_info["controls"]), control_keys(s_info), strict=True
                    ):
                        stop = limit_reached()
                        if stop is not None or not follow(sid, ctrl, key, tried):
                            break
                elif deferred:
                    # A second pass for answers behind two controls that were both there from the start, such as
                    # a choice and an "Apply" button. Its own bound is no sign of a task too large for the crawl.
                    deferred = deque(entry for entry in deferred if sooner(cast(int, states[entry[0]]["depth"])))
                    if not deferred:
                        continue
                    # The page with the fewest presses goes next, each in the order its controls were skipped.
                    anchors = [str(states[entry[0]]["anchor_url"]) for entry in deferred]
                    pick = min(range(len(deferred)), key=lambda i: page_presses[anchors[i]])
                    sid, ctrl, key = deferred[pick]
                    del deferred[pick]
                    second_pass = True
                    stop = limit_reached()
                    if stop is None:
                        follow(sid, ctrl, key, ())
                else:
                    break
            crawl_limit = None if second_pass else stop

            ctx.close()
            browser.close()
    finally:
        server.shutdown()

    summary.update(
        score_crawl(
            states=states,
            edges=edges,
            goals=goals,
            broken_links=broken_links,
            checked_links=checked_links,
            broken_assets=broken_assets,
            mobile_check=mobile_check,
            search_probe=search_probe,
            crawl_limit=crawl_limit,
        )
    )
    (output / "audit.json").write_text(
        json.dumps(
            {
                "summary": summary,
                "broken_links": list(broken_links.values()),
                "broken_assets": [{"url": url, "status": code} for url, code in broken_assets.items()],
            },
            sort_keys=True,
        )
    )
    return summary


def score_crawl(
    *,
    states: Mapping[str, Mapping[str, object]],
    edges: Sequence[Mapping[str, object]],
    goals: Sequence[Mapping[str, object]],
    broken_links: Mapping[str, object],
    checked_links: Collection[str],
    broken_assets: Mapping[str, int],
    mobile_check: Mapping[str, object],
    search_probe: Mapping[str, object],
    crawl_limit: str | None = None,
) -> dict[str, object]:
    """Compute goal outcomes, navigation steps, and metrics from a completed crawl graph."""
    root_s = cast(dict[str, object], states["S0"]["info"])
    landing_hidden_menu = cast(int, root_s["visible_direct_nav"]) == 0
    landing_friction = LIMITS["landing_hidden_menu_friction"] if landing_hidden_menu else 0.0

    rev_adj: dict[str, list[str]] = {sid: [] for sid in states}
    fwd_edges: dict[str, list[Mapping[str, object]]] = {sid: [] for sid in states}
    for e in edges:
        src, dst = str(e["from"]), str(e["to"])
        if src in fwd_edges and dst in rev_adj:
            fwd_edges[src].append(e)
            rev_adj[dst].append(src)

    referenced_states: dict[str, dict[str, object]] = {}
    goal_outcomes: list[dict[str, object]] = []

    for g in goals:
        fact, terms = text = GoalText.of(g)
        matching_states: list[tuple[int, float, bool, str]] = []
        for sid, st in states.items():
            s_info = cast(dict[str, object], st["info"])
            if text.shown_on(s_info):
                y_pos = 0
                structured = True
                for blk in cast(list[dict[str, object]], s_info["blocks"]):
                    btext = normalize(str(blk["text"]))
                    if fact in btext:
                        y_pos = cast(int, blk["y"])
                        structured = bool(blk.get("structured", True))
                        break
                    if any(term in btext for term in terms):
                        y_pos = cast(int, blk["y"])
                        structured = bool(blk.get("structured", True))
                matching_states.append((cast(int, st["depth"]), round(y_pos / DESKTOP[1], 2), structured, sid))

        if not matching_states:
            goal_outcomes.append(
                {
                    "id": g["id"],
                    "reachable": False,
                    "min_depth": None,
                    "scroll_vp": None,
                    "options_scanned": None,
                    "structured": False,
                    "click_efficiency": 0.0,
                    "on_page_efficiency": 0.0,
                    "steps": [],
                }
            )
            continue

        target_ids = [sid for _, _, _, sid in matching_states]
        dist_to_goal: dict[str, int] = {}
        rqueue: deque[str] = deque()
        for tid in target_ids:
            dist_to_goal[tid] = 0
            rqueue.append(tid)
        while rqueue:
            cur = rqueue.popleft()
            for prev_id in rev_adj.get(cur, []):
                if prev_id not in dist_to_goal:
                    dist_to_goal[prev_id] = dist_to_goal[cur] + 1
                    rqueue.append(prev_id)

        matching_states.sort()
        min_depth = dist_to_goal.get("S0", matching_states[0][0])
        best_target = min(
            [item for item in matching_states if item[0] == min_depth] or matching_states,
            key=lambda item: (item[0], item[1]),
        )
        dest_scroll_vp, dest_structured = best_target[1], best_target[2]

        steps: list[dict[str, object]] = []
        cur = "S0"
        visited_in_path = {"S0"}
        options_scanned = 0
        scan_cost = 0.0
        step_scroll_vp = 0.0
        while dist_to_goal.get(cur, 999) > 0:
            cur_dist = dist_to_goal[cur]
            advancing = [e for e in fwd_edges[cur] if dist_to_goal.get(str(e["to"]), 999) == cur_dist - 1]
            if not advancing:
                break
            st_info = cast(dict[str, object], states[cur]["info"])
            deduped = unique_candidates(st_info)
            options_scanned += len(deduped)
            scan_cost += screen_scan_cost(len(deduped))
            ctrl_y = min(cast(int, e["y"]) for e in advancing)
            step_scroll_vp += max(0.0, (ctrl_y - 720) / DESKTOP[1])

            if cur not in referenced_states:
                referenced_states[cur] = {
                    "headings": cast(list[str], st_info["headings"]),
                    "candidates": deduped,
                }
            correct = sorted({(str(e["label"]), str(e["parent_heading"])) for e in advancing})
            steps.append({"state_id": cur, "correct": [[lbl, ph] for lbl, ph in correct]})
            best_edge = min(
                advancing,
                key=lambda e: (
                    not bool(e.get("in_nav")),
                    len(cast(list[object], cast(dict[str, object], states[str(e["to"])]["info"])["controls"])),
                    cast(int, e["y"]),
                    str(e["to"]),
                ),
            )
            next_id = str(best_edge["to"])
            if next_id in visited_in_path:
                break
            visited_in_path.add(next_id)
            cur = next_id

        if min_depth == 0:
            options_scanned = len(unique_candidates(root_s))
            scan_cost = screen_scan_cost(options_scanned)
        total_scroll_vp = round(step_scroll_vp + dest_scroll_vp, 2)
        prose_friction = 0.0 if dest_structured else LIMITS["prose_wall_friction"]
        on_page_friction = scan_cost + total_scroll_vp + landing_friction + prose_friction

        click_eff = round(1.0 / (1.0 + LIMITS["click_slope"] * min_depth), 4)
        on_page_eff = round(1.0 / (1.0 + LIMITS["on_page_slope"] * on_page_friction), 4)
        goal_outcomes.append(
            {
                "id": g["id"],
                "reachable": True,
                "min_depth": min_depth,
                "scroll_vp": total_scroll_vp,
                "options_scanned": options_scanned,
                "structured": dest_structured,
                "click_efficiency": click_eff,
                "on_page_efficiency": on_page_eff,
                "steps": steps,
            }
        )

    goal_count = max(len(goal_outcomes), 1)
    reached = [o for o in goal_outcomes if o["reachable"]]
    reachability = len(reached) / goal_count if goal_outcomes else 1.0
    broken = len(broken_links) + len(broken_assets)
    link_health = 1.0 - broken / max(len(checked_links) + len(broken_assets), 1)
    search_mult = (
        1.0 if (not search_probe["present"] or bool(search_probe["works"])) else LIMITS["broken_search_multiplier"]
    )
    mobile_mult = (
        LIMITS["overflow_multiplier"]
        if (bool(mobile_check.get("overflow")) or not bool(mobile_check.get("nav_above_fold")))
        else 1.0
    )
    overflow_mult = LIMITS["overflow_multiplier"] if bool(root_s["overflow"]) else 1.0
    site_health = round(link_health * search_mult * mobile_mult * overflow_mult, 4)

    click_efficiency = (
        round(math.fsum(cast(float, o["click_efficiency"]) for o in goal_outcomes) / goal_count, 4)
        if goal_outcomes
        else 1.0
    )
    on_page_efficiency = (
        round(math.fsum(cast(float, o["on_page_efficiency"]) for o in goal_outcomes) / goal_count, 4)
        if goal_outcomes
        else 1.0
    )

    return {
        "status": 200,
        "rendered": True,
        "states_crawled": len(states),
        "crawl_limit": crawl_limit,
        "edges_discovered": len(edges),
        "landing_hidden_menu": landing_hidden_menu,
        "broken_link_count": len(broken_links),
        "broken_asset_count": len(broken_assets),
        "search_probe": dict(search_probe),
        "mobile_check": dict(mobile_check),
        "metrics": {
            "reachability": round(reachability, 4),
            "site_health": site_health,
            "click_efficiency": click_efficiency,
            "on_page_efficiency": on_page_efficiency,
        },
        "states": referenced_states,
        "goal_outcomes": goal_outcomes,
    }


def main() -> int:
    """CLI entrypoint reading frozen wayfinding goals from stdin and printing JSON summary."""
    raw = sys.stdin.read().strip()
    goals = cast(list[dict[str, object]], json.loads(raw)) if raw else []
    print(printed_summary(audit(SUBMISSION, goals, OUTPUT)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
