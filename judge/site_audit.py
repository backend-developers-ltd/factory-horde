#!/usr/local/bin/python3
"""Render the submitted static site under pinned settings and print the scripted findings of visual-v1.

Runs in the networkless application sandbox without arguments. Exit status 0 means the audit ran, whatever it
found; any other status is a judge-side failure.
"""

import functools
import http.server
import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, cast
from urllib.parse import urlsplit

from playwright.sync_api import Browser, Error, Page, sync_playwright

ROUTINE = "visual-v1"
SUBMISSION = Path("/submission")
OUTPUT = Path("/tmp/visual")
AXE = Path("/usr/local/share/factory-horde/axe.min.js")
DESKTOP, MOBILE, TABLET = (1280, 800), (390, 844), (768, 1024)
PNG_LIMIT = 2 * 1024 * 1024
SKIPPED = {"node_modules"}
# Thresholds of this routine version.
SMALL_TEXT_SHARE = 0.2
CONTRAST_NODES = 3
LISTED = 10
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
  const boxes = [];
  let chars = 0, small = 0;
  for (const el of elements) {
    const nodes = [...el.childNodes].filter(n => n.nodeType === 3 && n.textContent.trim());
    if (!nodes.length) continue;
    const count = nodes.reduce((sum, n) => sum + n.textContent.trim().length, 0);
    chars += count;
    if (parseFloat(getComputedStyle(el).fontSize) < 12) small += count;
    const range = document.createRange();
    range.setStartBefore(nodes[0]);
    range.setEndAfter(nodes[nodes.length - 1]);
    const r = range.getBoundingClientRect();
    if (r.width > 0 && r.height > 0 && boxes.length < 300) boxes.push({el, r});
  }
  let overlaps = 0;
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const a = boxes[i], b = boxes[j];
    if (a.el.contains(b.el) || b.el.contains(a.el)) continue;
    const w = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left);
    const h = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
    if (w > 0 && h > 0 && w * h >= 0.3 * Math.min(a.r.width * a.r.height, b.r.width * b.r.height)) overlaps++;
  }
  const large = el => {
    const r = el.getBoundingClientRect();
    return r.width >= 100 && r.height >= 100 && r.width * r.height >= 22500;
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
    overflow: document.documentElement.scrollWidth > window.innerWidth + 1,
    scroll_height: document.documentElement.scrollHeight,
    text_chars: chars,
    small_text_share: chars ? Math.round(1000 * small / chars) / 1000 : 0,
    overlaps,
    broken: images.filter(i => !loaded(i)).length,
    distorted,
    candidates,
  };
})()"""

CONTRAST = """axe.run(document, {runOnly: ['color-contrast'], resultTypes: ['violations', 'incomplete']}).then(r => ({
  violations: r.violations.reduce((sum, v) => sum + v.nodes.length, 0),
  incomplete: r.incomplete.reduce((sum, v) => sum + v.nodes.length, 0),
}))"""

type Run = Callable[[str], object]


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


def isolated(page: Page) -> Run:
    """Evaluate in a JavaScript world of our own, so page scripts cannot redefine what the checks call.

    Raises:
        RuntimeError: An expression failed.
    """
    session = cast(Session, page.context.new_cdp_session(page))
    tree = cast(dict[str, dict[str, dict[str, str]]], session.send("Page.getFrameTree"))
    frame = tree["frameTree"]["frame"]["id"]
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


def open_view(
    browser: Browser, url: str, size: tuple[int, int], events: dict[str, list[str]], scale: float = 1
) -> tuple[Page, Run, int]:
    """Load the page at one viewport with pinned settings and wait for it to settle."""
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
    page.on("requestfailed", lambda request: events["failed"].append(request.url))
    page.on("response", lambda response: events["failed"].append(response.url) if response.status >= 400 else None)
    status = 0
    try:
        response = page.goto(url, wait_until="load", timeout=15000)
        status = response.status if response is not None else 0
    except Error:
        pass
    run = isolated(page)
    if status == 200:
        run(SETTLE)
    return page, run, status


def shoot(
    browser: Browser, page: Page, run: Run, url: str, size: tuple[int, int], name: str, y: int
) -> dict[str, object]:
    """Save one viewport screenshot; one over the view limit is captured again at half scale."""
    path = OUTPUT / f"{name}.png"
    run(f"window.scrollTo(0, {y})")
    page.wait_for_timeout(200)
    page.screenshot(path=str(path), animations="disabled", caret="hide", scale="css")
    scale = 1.0
    if path.stat().st_size > PNG_LIMIT:
        scale = 0.5
        small, small_run, _ = open_view(browser, url, size, {"errors": [], "failed": []}, scale)
        small_run(f"window.scrollTo(0, {y})")
        small.wait_for_timeout(200)
        small.screenshot(path=str(path), animations="disabled", caret="hide", scale="device")
        small.context.close()
    return {"path": str(path), "scale": scale, "scroll_y": y}


def relative(url: str, origin: str) -> str:
    """Same-site URLs as paths, so the report carries no port; other URLs bounded."""
    return (urlsplit(url).path or "/") if url.startswith(origin) else url[:200]


def audit() -> dict[str, object]:
    """Produce the summary of one audit."""
    summary: dict[str, object] = {"routine": ROUTINE, "site": None, "rendered": False, "defects": []}
    root = site_root(SUBMISSION)
    if root is None:
        return summary
    summary["site"] = (root / "index.html").relative_to(SUBMISSION).as_posix()
    OUTPUT.mkdir(parents=True, exist_ok=True)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    url = origin + "/"
    axe = AXE.read_text()
    events: dict[str, list[str]] = {"errors": [], "failed": []}
    measured: dict[str, dict[str, object]] = {}
    shots: dict[str, object] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(args=ARGS)
        for label, size in (("1280", DESKTOP), ("390", MOBILE), ("768", TABLET)):
            page, run, status = open_view(browser, url, size, events)
            if status != 200:
                summary["status"] = status
                browser.close()
                return summary
            view = cast(dict[str, object], run(MEASURE))
            if label != "768":
                run(axe)
                view["contrast"] = run(CONTRAST)
                top = "desktop-top" if label == "1280" else "mobile-top"
                shots[top] = shoot(browser, page, run, url, size, top, 0)
            if label == "1280":
                y = min(size[1], max(0, cast(int, view["scroll_height"]) - size[1]))
                shots["desktop-second"] = shoot(browser, page, run, url, size, "desktop-second", y)
            measured[label] = view
            page.context.close()
        browser.close()
    server.shutdown()
    failed = sorted({relative(u, origin) for u in events["failed"]} - {"/favicon.ico"})
    primary = [measured["1280"], measured["390"]]
    contrast = [cast(dict[str, int], view["contrast"]) for view in primary]
    blank = all(view["text_chars"] == 0 and view["candidates"] == 0 for view in primary)
    defects = {
        "assets": bool(failed),
        "overflow": any(view["overflow"] for view in measured.values()),
        "overlap": any(cast(int, view["overlaps"]) > 0 for view in primary),
        "small_text": any(cast(float, view["small_text_share"]) > SMALL_TEXT_SHARE for view in primary),
        "contrast": any(item["violations"] >= CONTRAST_NODES for item in contrast),
    }
    summary.update(
        status=200,
        rendered=not blank,
        blank=blank,
        page_errors=len(events["errors"]),
        failed_requests=failed[:LISTED],
        failed_request_count=len(failed),
        overflow={label: view["overflow"] for label, view in sorted(measured.items())},
        overlaps={label: view["overlaps"] for label, view in sorted(measured.items()) if label != "768"},
        small_text_share={
            label: view["small_text_share"] for label, view in sorted(measured.items()) if label != "768"
        },
        contrast={"1280": contrast[0], "390": contrast[1]},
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
    print(json.dumps(audit(), sort_keys=True))
    sys.exit(0)
