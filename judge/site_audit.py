#!/usr/local/bin/python3
"""Render the submitted site under pinned settings and print the scripted findings of visual-v1.

Runs in the application sandbox: without arguments it serves and audits the project's static site, and with a URL
it audits the web application that already answers there. Exit status 0 means the audit ran, whatever it
found; any other status is a judge-side failure.
"""

import functools
import http.server
import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal, Protocol, cast
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Error, Page, Request, Response, TimeoutError, sync_playwright

ROUTINE = "visual-v1"
SUBMISSION = Path("/submission")
OUTPUT = Path("/tmp/visual")
AXE = Path("/usr/local/share/factory-horde/axe.min.js")
DEFINITION = json.loads((Path(__file__).with_name("visual") / f"{ROUTINE}.json").read_text())
# The defect names this audit reports; render's rules in the definition name exactly these.
AUDIT_FINDINGS = ("assets", "overflow", "overlap", "small_text", "contrast")
DESKTOP, TABLET, MOBILE = (
    cast(tuple[int, int], tuple(DEFINITION["viewports"][name])) for name in ("desktop", "tablet", "mobile")
)
# Summary keys of each view, its width as text.
WIDE, MID, NARROW = (str(size[0]) for size in (DESKTOP, TABLET, MOBILE))
PNG_LIMIT = 2 * 1024 * 1024
SKIPPED = {"node_modules"}
LISTED = 10
# How often a page may move on to another one by script, such as from an entry page to a login form.
NAVIGATIONS = 3
LOAD_MS = 15000
# The statuses of a page worth auditing: a file of a static site, or any answer by which an application counts as
# running (installer/README.md#web-application-tasks), such as a login form sent with status 401.
FILE, ANSWER = range(200, 201), range(200, 500)
ARGS = ["--font-render-hinting=none", "--disable-lcd-text", "--hide-scrollbars"]

SETTLE = """(async () => {
  await document.fonts.ready;
  const step = window.innerHeight;
  const limit = Math.min(document.documentElement.scrollHeight, 20 * step);
  for (let y = 0; y < limit; y += step) { window.scrollTo(0, y); await new Promise(r => setTimeout(r, 100)); }
  window.scrollTo(0, 0);
  const pending = [...document.images].filter(i => !i.complete)
    .map(i => new Promise(r => { i.addEventListener('load', r); i.addEventListener('error', r); }));
  await Promise.race([Promise.all(pending), new Promise(r => setTimeout(r, 5000))]);
  await new Promise(r => setTimeout(r, 300));
  return true;
})()"""

MEASURE = """(() => {
  const shown = el => {
    const s = getComputedStyle(el), r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && Number(s.opacity) > 0.05 && r.width > 0 && r.height > 0;
  };
  const elements = document.body ? [...document.body.querySelectorAll('*')].filter(shown) : [];
  // Text counts as painted only outside layers that float over the page (fixed or sticky, such as consent banners
  // and navigation bars), where no ancestor fades it out, and within what its ancestors' overflow leaves visible.
  const painted = el => {
    const clip = {left: -Infinity, top: -Infinity, right: Infinity, bottom: Infinity};
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const s = getComputedStyle(e);
      if (s.position === 'fixed' || s.position === 'sticky' || Number(s.opacity) <= 0.05) return null;
      if (e !== document.body && (s.overflowX !== 'visible' || s.overflowY !== 'visible')) {
        const r = e.getBoundingClientRect();
        clip.left = Math.max(clip.left, r.left); clip.top = Math.max(clip.top, r.top);
        clip.right = Math.min(clip.right, r.right); clip.bottom = Math.min(clip.bottom, r.bottom);
      }
    }
    return clip;
  };
  // One box per rendered line of each text node, so wrapped and inline text is compared by its glyph runs.
  const lines = [];
  const range = document.createRange();
  let chars = 0, small = 0, texts = 0;
  for (const el of elements) {
    const nodes = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
    if (!nodes.length) continue;
    const count = nodes.reduce((sum, n) => sum + n.textContent.trim().length, 0);
    chars += count;
    texts++;
    if (parseFloat(getComputedStyle(el).fontSize) < LIMITS.R4.min_font_px) small += count;
    const clip = lines.length < 1000 ? painted(el) : null;
    if (!clip) continue;
    for (const node of nodes) {
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        const box = {el, left: Math.max(r.left, clip.left), top: Math.max(r.top, clip.top),
          right: Math.min(r.right, clip.right), bottom: Math.min(r.bottom, clip.bottom)};
        if (box.right - box.left > LIMITS.R3.min_box_px && box.bottom - box.top > LIMITS.R3.min_box_px) {
          lines.push(box);
        }
      }
    }
  }
  const area = b => (b.right - b.left) * (b.bottom - b.top);
  // Two texts overlap when their line boxes intersect and one of them is what is painted on top at that place:
  // text under an opaque cover, such as an image or a card stacked over it, is not seen.
  const hit = (line, x, y) => {
    const left = Math.max(0, x - window.innerWidth / 2), up = Math.max(0, y - window.innerHeight / 2);
    window.scrollTo({left, top: up, behavior: 'instant'});
    const top = document.elementFromPoint(x - window.scrollX, y - window.scrollY);
    return Boolean(top) && line.el.contains(top);
  };
  const index = new Map();
  const pairs = new Set();
  let probes = 0;
  for (let i = 0; i < lines.length; i++) for (let j = i + 1; j < lines.length; j++) {
    const a = lines[i], b = lines[j];
    if (a.el === b.el || a.el.contains(b.el) || b.el.contains(a.el)) continue;
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    if (w <= 0 || h <= 0 || w * h < LIMITS.R3.min_overlap_share * Math.min(area(a), area(b))) continue;
    for (const el of [a.el, b.el]) if (!index.has(el)) index.set(el, index.size);
    const key = index.get(a.el) + ':' + index.get(b.el);
    if (pairs.has(key)) continue;
    if (probes++ < 200) {
      const x = Math.max(a.left, b.left), y = Math.max(a.top, b.top);
      if (!hit(a, x + w / 2, y + h / 2) && !hit(b, x + w / 2, y + h / 2)) continue;
      // The text underneath must show somewhere beside the other one; hidden under a cover it is not seen at all.
      const under = hit(a, x + w / 2, y + h / 2) ? b : a;
      const beside = [0.1, 0.5, 0.9].map(share => under.left + share * (under.right - under.left))
        .filter(point => point < x || point > x + w);
      if (beside.length && !beside.some(point => hit(under, point, (under.top + under.bottom) / 2))) continue;
    }
    pairs.add(key);
  }
  window.scrollTo({left: 0, top: 0, behavior: 'instant'});
  const overlaps = pairs.size;
  const large = el => {
    const r = el.getBoundingClientRect();
    return r.width >= LIMITS.P1.min_side_px && r.height >= LIMITS.P1.min_side_px
      && r.width * r.height >= LIMITS.P1.min_area_px;
  };
  const vector = i => /\\.svg([?#]|$)|^data:image\\/svg/i.test(i.currentSrc || i.src);
  const images = [...document.images].filter(i => i.getAttribute('src') || i.getAttribute('srcset'));
  const loaded = i => i.complete && (i.naturalWidth > 0 || vector(i));
  const distorted = images.filter(i => loaded(i) && shown(i) && i.naturalWidth > 0 && i.naturalHeight > 0
    && getComputedStyle(i).objectFit === 'fill'
    && Math.abs((i.clientWidth / i.clientHeight) / (i.naturalWidth / i.naturalHeight) - 1) > 0.1).length;
  const candidates = elements.filter(el => {
    if (!large(el)) return false;
    if (el.tagName === 'IMG') return loaded(el);
    if (['svg', 'CANVAS', 'VIDEO'].includes(el.tagName)) return true;
    return getComputedStyle(el).backgroundImage !== 'none';
  }).length;
  return {
    overflow: document.documentElement.scrollWidth > window.innerWidth + LIMITS.R2.tolerance_px,
    scroll_height: document.documentElement.scrollHeight,
    text_chars: chars,
    small_text_share: chars ? Math.round(1000 * small / chars) / 1000 : 0,
    overlaps,
    text_elements: texts,
    // A failed image is complete without pixels; one not yet fetched is pending, and a hidden one is not seen.
    broken: images.filter(i => i.complete && !loaded(i) && shown(i)).length,
    distorted,
    candidates,
  };
})()"""

CONTRAST = """axe.run(document, {runOnly: ['color-contrast'], resultTypes: ['violations', 'incomplete']}).then(r => ({
  violations: r.violations.reduce((sum, v) => sum + v.nodes.length, 0),
  incomplete: r.incomplete.reduce((sum, v) => sum + v.nodes.length, 0),
}))"""

type Run = Callable[[str], object]


def load_limits() -> dict[str, dict[str, float]]:
    """The limits of render's rules and imagery's requirements from the packaged definition, by their id."""
    return {
        item["id"]: item["limits"]
        for category in DEFINITION["categories"]
        for item in [*category.get("rules", []), *category.get("requires", [])]
        if item.get("limits")
    }


LIMITS = load_limits()


def measure_script() -> str:
    """The measuring script with the definition's limits bound as a constant."""
    return MEASURE.replace("(() => {", "(() => {\n  const LIMITS = " + json.dumps(LIMITS, sort_keys=True) + ";", 1)


def site_root(root: Path) -> Path | None:
    """The site's directory by a fixed rule: the project root's index.html, else the single shallowest one."""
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

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class's parameter name
        pass


class Session(Protocol):
    """The part of Playwright's CDP session used here, with typed messages."""

    def send(self, method: str, params: dict[str, object] | None = None) -> dict[str, object]: ...


class UnsettledError(Exception):
    """The page keeps moving on to another one, or to one that does not load."""


def document(session: Session) -> tuple[str, str]:
    """The main frame and the document it shows, whose identity changes with every navigation to another page."""
    tree = cast(dict[str, dict[str, dict[str, str]]], session.send("Page.getFrameTree"))
    frame = tree["frameTree"]["frame"]
    return frame["id"], frame["loaderId"]


def settled[T](page: Page, work: Callable[[Run], T]) -> T:
    """Work on the page where a visitor ends up, from the start again when a script moves on to another page.

    Raises:
        UnsettledError: No page stayed.
        Error: The browser failed for another reason.
    """
    session = cast(Session, page.context.new_cdp_session(page))
    for _ in range(NAVIGATIONS + 1):
        try:
            page.wait_for_load_state("load", timeout=LOAD_MS)
        except TimeoutError as error:
            raise UnsettledError from error
        frame, shown = document(session)
        try:
            run = isolated(session, frame)
            run(SETTLE)
            result = work(run)
            # Fails if the page has moved on since the last measurement, so that everything shows one page.
            run("true")
            return result
        except Error:
            if document(session)[1] == shown:
                raise
    raise UnsettledError


def isolated(session: Session, frame: str) -> Run:
    """Evaluate in a JavaScript world of our own, so page scripts cannot redefine what the checks call.

    Raises:
        RuntimeError: An expression failed.
    """
    world = session.send("Page.createIsolatedWorld", {"frameId": frame, "worldName": ROUTINE})["executionContextId"]

    def run(expression: str) -> object:
        result = cast(
            dict[str, dict[str, object]],
            session.send(
                "Runtime.evaluate",
                {"expression": expression, "contextId": world, "returnByValue": True, "awaitPromise": True},
            ),
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"Measurement failed: {result['exceptionDetails'].get('text')}")
        return result["result"].get("value")

    return run


def shows(request: Request, page: Page) -> bool:
    """Whether the request is for a page itself, not for something on it."""
    return request.is_navigation_request() and request.frame == page.main_frame


def refused(response: Response, page: Page, pages: range) -> bool:
    """A failed request; a script asking a web application who is signed in may be told that nobody is."""
    asked = response.status == 401 and response.request.resource_type in ("fetch", "xhr")
    fine = response.status in pages and shows(response.request, page)
    return response.status >= 400 and not asked and not fine


def open_view(
    browser: Browser, url: str, size: tuple[int, int], events: dict[str, list[str]], pages: range, scale: float = 1
) -> tuple[Page, int]:
    """Load the page at one viewport with pinned settings; returns it with its status, 0 when it does not load."""
    context = browser.new_context(
        viewport={"width": size[0], "height": size[1]},
        device_scale_factor=scale,
        locale="en-US",
        timezone_id="UTC",
        color_scheme="light",
        reduced_motion="reduce",
        service_workers="block",
    )
    page = context.new_page()
    page.on("pageerror", lambda error: events["errors"].append(str(error)))
    # Only the browser aborts a request, when a page cancels it or moves on; the server has not failed it.
    page.on(
        "requestfailed",
        lambda request: events["failed"].append(request.url) if request.failure != "net::ERR_ABORTED" else None,
    )
    page.on(
        "response", lambda response: events["failed"].append(response.url) if refused(response, page, pages) else None
    )
    answers: list[int] = []
    page.on("response", lambda response: answers.append(response.status) if shows(response.request, page) else None)
    try:
        response = page.goto(url, wait_until="load", timeout=LOAD_MS)
        return page, response.status if response is not None else 0
    except TimeoutError:
        return page, 0
    except Error:
        # A script that moves on before the page has loaded interrupts this; a page that was never sent did not load.
        return page, answers[-1] if answers else 0


def shoot(
    browser: Browser, page: Page, run: Run, url: str, size: tuple[int, int], pages: range, name: str, y: int
) -> dict[str, object]:
    """Save one viewport screenshot; one over the view limit is captured again at half scale."""
    path = OUTPUT / f"{name}.png"

    def snap(shown: Page, evaluate: Run, scale: Literal["css", "device"]) -> None:
        evaluate(f"window.scrollTo(0, {y})")
        shown.wait_for_timeout(200)
        shown.screenshot(path=str(path), animations="disabled", caret="hide", scale=scale)

    snap(page, run, "css")
    scale = 1.0
    if path.stat().st_size > PNG_LIMIT:
        scale = 0.5
        small, _ = open_view(browser, url, size, {"errors": [], "failed": []}, pages, scale)
        settled(small, lambda evaluate: snap(small, evaluate, "device"))
        small.context.close()
    return {"path": str(path), "scale": scale, "scroll_y": y}


def look(
    browser: Browser, page: Page, url: str, size: tuple[int, int], pages: range, run: Run
) -> tuple[dict[str, object], dict[str, object]]:
    """Measure the page at one viewport and save the screenshots that belong to it."""
    view = cast(dict[str, object], run(measure_script()))
    shots: dict[str, object] = {}
    if size == TABLET:
        return view, shots
    run(AXE.read_text())
    view["contrast"] = run(CONTRAST)
    take = functools.partial(shoot, browser, page, run, url, size, pages)
    top = "desktop-top" if size == DESKTOP else "mobile-top"
    shots[top] = take(top, 0)
    if size == DESKTOP:
        y = min(size[1], max(0, cast(int, view["scroll_height"]) - size[1]))
        shots["desktop-second"] = take("desktop-second", y)
    return view, shots


def relative(url: str, origin: str) -> str:
    """Same-site URLs as paths, so the report carries no port; every URL bounded."""
    return ((urlsplit(url).path or "/") if urlsplit(url).netloc == urlsplit(origin).netloc else url)[:200]


def audit(running: str | None = None) -> dict[str, object]:
    """Produce the summary of one audit, of the project's static site or of a web application already running."""
    summary: dict[str, object] = {"routine": ROUTINE, "site": running, "rendered": False, "defects": []}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if running is not None:
        return visit(running, summary, ANSWER)
    root = site_root(SUBMISSION)
    if root is None:
        return summary
    summary["site"] = (root / "index.html").relative_to(SUBMISSION).as_posix()
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        return visit(f"http://127.0.0.1:{server.server_address[1]}/", summary, FILE)
    finally:
        server.shutdown()


def visit(url: str, summary: dict[str, object], pages: range) -> dict[str, object]:
    """Load the page at every viewport, measure it, save its screenshots and complete the summary."""
    events: dict[str, list[str]] = {"errors": [], "failed": []}
    measured: dict[str, dict[str, object]] = {}
    shots: dict[str, object] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=ARGS)
        for label, size in ((WIDE, DESKTOP), (NARROW, MOBILE), (MID, TABLET)):
            page, status = open_view(browser, url, size, events, pages)
            summary["status"] = status
            if status not in pages:
                browser.close()
                return summary
            try:
                measured[label], taken = settled(page, functools.partial(look, browser, page, url, size, pages))
            except UnsettledError:
                summary["unsettled"] = True
                browser.close()
                return summary
            shots.update(taken)
            page.context.close()
        browser.close()
    requests = sorted({relative(u, url) for u in events["failed"]} - {"/favicon.ico"})
    primary = [measured[WIDE], measured[NARROW]]
    contrast: list[dict[str, float]] = []
    for view in primary:
        found = cast(dict[str, int], view["contrast"])
        share = round(found["violations"] / max(cast(int, view["text_elements"]), 1), 3)
        contrast.append({**found, "share": share})
    blank = all(view["text_chars"] == 0 and view["candidates"] == 0 for view in primary)
    small_text, low_contrast = LIMITS["R4"], LIMITS["R5"]
    observed = {
        "assets": bool(requests),
        "overflow": any(view["overflow"] for view in measured.values()),
        "overlap": any(cast(int, view["overlaps"]) > 0 for view in primary),
        "small_text": any(cast(float, view["small_text_share"]) > small_text["max_share"] for view in primary),
        "contrast": any(
            item["violations"] >= low_contrast["min_elements"] and item["share"] >= low_contrast["min_share"]
            for item in contrast
        ),
    }
    defects = {name: observed[name] for name in AUDIT_FINDINGS}
    summary.update(
        rendered=not blank,
        blank=blank,
        page_errors=len(events["errors"]),
        failed_requests=requests[:LISTED],
        failed_request_count=len(requests),
        overflow={label: view["overflow"] for label, view in sorted(measured.items())},
        overlaps={label: view["overlaps"] for label, view in sorted(measured.items()) if label != MID},
        small_text_share={label: view["small_text_share"] for label, view in sorted(measured.items()) if label != MID},
        contrast={WIDE: contrast[0], NARROW: contrast[1]},
        imagery={
            "present": any(cast(int, view["candidates"]) > 0 for view in primary),
            "candidates": max(cast(int, view["candidates"]) for view in primary),
            "broken": max(cast(int, view["broken"]) for view in primary),
            "distorted": max(cast(int, view["distorted"]) for view in primary),
        },
        defects=sorted(name for name, found in defects.items() if found),
        screenshots=shots,
    )
    (OUTPUT / "audit.json").write_text(
        json.dumps({"summary": summary, "views": measured, "events": events}, sort_keys=True)
    )
    return summary


if __name__ == "__main__":
    print(json.dumps(audit(sys.argv[1] if len(sys.argv) > 1 else None), sort_keys=True))
    sys.exit(0)
