#!/usr/local/bin/python3
"""Probe the running web application and print the scripted findings of security-v1.

Runs in the application sandbox, with the URL the application answers at. It only sends requests and reads what
comes back: the headers of the entry page, the project's sensitive files by their paths, a missing page, and the
pages and forms it reaches by links, whose forms it submits with probe input. Exit status 0 means the probe ran,
whatever it found; any other status is a judge-side failure.
"""

import fnmatch
import http.client
import json
import re
import secrets
import string
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.parse import quote, urljoin, urlsplit

from playwright.sync_api import BrowserContext, Error, Page, Response, sync_playwright

ROUTINE = "security-v1"
SUBMISSION = Path("/submission")
DEFINITION = json.loads((Path(__file__).with_name("security") / f"{ROUTINE}.json").read_text())
PROBE = cast(dict[str, int], DEFINITION["probe"])
# The finding names this probe reports; the definition's gates, caps and rules name exactly these.
PROBE_FINDINGS = (
    "database_error",
    "error_disclosure",
    "exposed_files",
    "no_content_security_policy",
    "no_content_type_options",
    "no_frame_protection",
    "reflected_markup",
    "session_cookie_flags",
    "version_disclosed",
)
# A page or form whose address or text says this changes what the probe could reach afterwards.
DESTRUCTIVE = re.compile(r"log ?out|sign ?out|delete|remove|destroy", re.IGNORECASE)
SESSION = re.compile(r"sess|sid|auth|token|jwt|login|remember", re.IGNORECASE)
CSRF = re.compile(r"csrf|xsrf", re.IGNORECASE)
VERSION = re.compile(r"\d+\.\d+")
# Project files that a web application must never serve, by name.
SENSITIVE = (
    ".env",
    ".env.*",
    "*.py",
    "requirements*.txt",
    "pyproject.toml",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "*.sqlite",
    "*.sqlite3",
    "*.db",
)
SENSITIVE_LIMIT = 40
ERRORS = (
    "Traceback (most recent call last)",
    "Werkzeug Debugger",
    "DEBUG = True",
    "Exception Value:",
    "node:internal/",
    "at Object.<anonymous>",
    "at Module._compile",
    "/site-packages/",
    "/node_modules/",
    "goroutine 1 [running]",
)
DATABASE_ERRORS = (
    "syntax error at or near",
    "syntax error at end of input",
    "unterminated quoted string",
    "unterminated quoted identifier",
    "You have an error in your SQL syntax",
    "unrecognized token:",
    '": syntax error',
    "SQLITE_ERROR",
    "SequelizeDatabaseError",
    "QueryFailedError",
    "PG::SyntaxError",
)
# What one summary lists of each kind, and how long a text from the application may be in it.
LISTED = 5
TEXT = 120
# The summary stays well inside the executor's 16 KiB capture of a command's output.
SUMMARY_BYTES = 12000
REQUEST_SECONDS = 10
LOAD_MS = 10000
SETTLE_MS = 3000
# Fills every field of one form with valid values, its text fields with the payload, and submits it as a user
# would, so that the page's own handlers run. Values go through the native setters, which frameworks observe.
FILL = """([index, payload, nonce]) => {
  const form = document.forms[index];
  if (!form) return -1;
  const set = (el, value) => {
    const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  };
  const typed = {email: `${nonce}@example.com`, url: `https://example.com/${nonce}`, password: `P-${nonce}-w1!`,
    tel: '5551234', date: '2026-01-01', number: null, range: null};
  let filled = 0;
  for (const el of form.elements) {
    if (el.disabled || el.readOnly) continue;
    const tag = el.tagName.toLowerCase(), type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'textarea' || (tag === 'input' && ['', 'text', 'search'].includes(type))) {
      set(el, payload); filled++;
    } else if (tag === 'input' && type in typed) {
      set(el, typed[type] ?? (el.min || '1'));
    } else if (tag === 'input' && (type === 'checkbox' || type === 'radio')) {
      if (!el.name || !form.querySelector(`[name="${CSS.escape(el.name)}"]:checked`)) el.checked = true;
    } else if (tag === 'select' && el.options.length) {
      el.selectedIndex = el.options.length > 1 ? 1 : 0;
    } else continue;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  }
  if (form.requestSubmit) form.requestSubmit(); else form.submit();
  return filled;
}"""
# The forms of a page that the probe may submit: by index, with what says where they lead.
FORMS = (
    """() => [...document.forms].map((f, i) => [i, `${f.getAttribute('action') || ''} ${f.innerText}`.slice(0, 300)])"""
)
LINKS = """() => [...document.querySelectorAll('a[href]')].map(a => [a.href, a.innerText.trim().slice(0, 100)])"""


class Probe:
    """One run against the application at one URL, collecting what it observes."""

    def __init__(self, url: str, nonce: str):
        self.url = url
        self.origin = urlsplit(url).netloc
        self.nonce = nonce
        self.started = time.monotonic()
        self.errors: list[dict[str, object]] = []
        self.database_errors: list[dict[str, object]] = []
        self.server_errors = 0
        self.watching = False
        self.pending: list[tuple[Response, bool]] = []

    def left(self) -> float:
        """Seconds left of the probe's own time."""
        return PROBE["seconds"] - (time.monotonic() - self.started)

    def path(self, url: str) -> str | None:
        """A same-origin URL as its path and query, without its fragment; None for any other URL."""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.netloc != self.origin:
            return None
        return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

    def fetch(self, path: str) -> tuple[int, dict[str, list[str]], bytes]:
        """One GET without the browser, its redirects not followed; status 0 when nothing answers."""
        parts = urlsplit(self.url)
        connection = http.client.HTTPConnection(
            parts.hostname or "localhost", parts.port or 80, timeout=REQUEST_SECONDS
        )
        try:
            connection.request("GET", path, headers={"Host": self.origin, "User-Agent": "Mozilla/5.0"})
            response = connection.getresponse()
            headers: dict[str, list[str]] = {}
            for name, value in response.getheaders():
                headers.setdefault(name.lower(), []).append(value)
            body = response.read(PROBE["body_bytes"])
        except OSError, http.client.HTTPException:
            return 0, {}, b""
        finally:
            connection.close()
        self.inspect(path, response.status, body.decode(errors="replace"))
        return response.status, headers, body

    def inspect(self, path: str, status: int, body: str, submitted: bool = False) -> None:
        """Record what a response discloses: errors with status 400 or more, database errors after a submission."""
        if status >= 500:
            self.server_errors += 1
        if status >= 400 and (found := next((s for s in ERRORS if s in body), None)) and len(self.errors) < LISTED:
            self.errors.append({"path": path[:TEXT], "status": status, "signature": found})
        if submitted and (found := next((s for s in DATABASE_ERRORS if s in body), None)):
            if len(self.database_errors) < LISTED:
                self.database_errors.append({"path": path[:TEXT], "status": status, "signature": found})

    def entry(self) -> tuple[int, str, dict[str, list[str]]]:
        """The entry page after up to five same-origin redirects: its status, path and headers."""
        path = urlsplit(self.url).path or "/"
        status, headers, _ = self.fetch(path)
        for _ in range(5):
            location = headers.get("location", [""])[0]
            following = self.path(urljoin(self.url, location)) if status in (301, 302, 303, 307, 308) else None
            if following is None:
                break
            path = following
            status, headers, _ = self.fetch(path)
        return status, path, headers

    def exposed(self) -> list[str]:
        """The probed paths that answer with a project file, a Git reference or environment variables."""
        found: list[str] = []
        files = sorted(
            path.relative_to(SUBMISSION).as_posix()
            for path in SUBMISSION.rglob("*")
            if "node_modules" not in path.parts
            and path.is_file()
            and not path.is_symlink()
            and any(fnmatch.fnmatchcase(path.name, pattern) for pattern in SENSITIVE)
        )[:SENSITIVE_LIMIT]
        for name in files:
            if self.left() <= 0:
                break
            status, _, body = self.fetch("/" + quote(name))
            with (SUBMISSION / name).open("rb") as source:
                content = source.read(PROBE["body_bytes"])
            if status == 200 and content and body == content:
                found.append("/" + name)
        checks: dict[str, Callable[[bytes], bool]] = {
            ".git/HEAD": lambda body: re.match(rb"(?:ref: refs/|[0-9a-f]{40}\s*$)", body) is not None,
            ".env": lambda body: (
                re.search(rb"(?m)^[A-Za-z_][A-Za-z0-9_]*=", body) is not None and b"<html" not in body.lower()
            ),
        }
        for name, shows in checks.items():
            if name not in files:
                status, _, body = self.fetch("/" + name)
                if status == 200 and shows(body):
                    found.append("/" + name)
        return sorted(path[:TEXT] for path in found)[:LISTED]

    def watch(self, page: Page) -> None:
        """Keep the documents and the answers to the page's own scripts, and whether a submission caused them."""

        def answered(response: Response) -> None:
            if response.request.resource_type in ("document", "xhr", "fetch"):
                self.pending.append((response, self.watching))

        page.on("response", answered)

    def close(self, page: Page) -> None:
        """Inspect what the page received while it was open, then close it."""
        for response, submitted in self.pending:
            path = self.path(response.url)
            if path is None or (response.status < 400 and not submitted):
                continue
            try:
                body = response.body()[: PROBE["body_bytes"]].decode(errors="replace")
            except Error:
                body = ""
            self.inspect(path, response.status, body, submitted)
        self.pending.clear()
        page.close()

    def open(self, context: BrowserContext, path: str) -> Page | None:
        """A new page loaded at one path, given time to settle; None when it does not load."""
        page = context.new_page()
        self.watch(page)
        try:
            page.goto(urljoin(self.url, path), wait_until="load", timeout=LOAD_MS)
        except Error:
            self.close(page)
            return None
        settle(page)
        return page

    def count(self, page: Page) -> int:
        """How many elements of the probe's markup the page holds."""
        for _ in range(2):
            try:
                return cast(int, page.evaluate("tag => document.getElementsByTagName(tag).length", self.nonce))
            except Error:
                settle(page)
        return 0

    def submit(self, context: BrowserContext, path: str, index: int, payload: str) -> str | None:
        """Submit one form of a page with the payload; returns the path the browser shows when the markup appears."""
        page = self.open(context, path)
        if page is None:
            return None
        self.watching = True
        try:
            page.evaluate(FILL, [index, payload, self.nonce])
            page.wait_for_timeout(300)
            settle(page)
            shown = self.path(page.url) or path
            return shown if self.count(page) else None
        except Error:
            return None
        finally:
            self.watching = False
            self.close(page)

    def crawl(self, context: BrowserContext) -> tuple[list[str], list[tuple[str, int]]]:
        """Open same-origin pages by their links; returns their paths and the forms that may be submitted."""
        queue, seen = ["/"], {"/"}
        pages: list[str] = []
        forms: list[tuple[str, int]] = []
        while queue and len(pages) < PROBE["pages"] and self.left() > 0:
            path = queue.pop(0)
            page = self.open(context, path)
            if page is None:
                continue
            try:
                links = cast(list[list[str]], page.evaluate(LINKS))
                found = cast(list[list[object]], page.evaluate(FORMS))
            except Error:
                self.close(page)
                continue
            self.close(page)
            pages.append(path)
            for index, text in found:
                if len(forms) < PROBE["forms"] and not DESTRUCTIVE.search(str(text)):
                    forms.append((path, cast(int, index)))
            for href, text in links:
                target = self.path(href)
                if target is not None and target not in seen and not DESTRUCTIVE.search(f"{target} {text}"):
                    seen.add(target)
                    queue.append(target)
        return pages, forms

    def browse(self) -> dict[str, object]:
        """Crawl, submit the forms with both payloads, look at every page again and read the cookies."""
        markup = f"\"'><{self.nonce}></{self.nonce}>"
        quotes = f"{self.nonce}'\""
        reflected: list[str] = []
        submissions = 0
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(locale="en-US", timezone_id="UTC", service_workers="block")
            # Only the application is probed: its pages cannot send the browser anywhere else.
            context.route("**/*", lambda route: route.continue_() if self.path(route.request.url) else route.abort())
            pages, forms = self.crawl(context)
            for path, index in forms:
                for payload in (markup, quotes):
                    if self.left() <= 0:
                        break
                    submissions += 1
                    if (shown := self.submit(context, path, index, payload)) is not None:
                        reflected.append(shown)
            for path in pages:
                if self.left() <= 0:
                    break
                if (page := self.open(context, path)) is not None:
                    if self.count(page):
                        reflected.append(path)
                    self.close(page)
            cookies = [
                {"name": str(cookie.get("name", ""))[:TEXT], "http_only": bool(cookie.get("httpOnly"))}
                for cookie in context.cookies()
                if SESSION.search(str(cookie.get("name", ""))) and not CSRF.search(str(cookie.get("name", "")))
            ]
            browser.close()
        return {
            "pages": [path[:TEXT] for path in pages],
            "forms": len(forms),
            "submissions": submissions,
            "reflected": sorted({path[:TEXT] for path in reflected})[:LISTED],
            "session_cookies": cookies[:LISTED],
        }


def settle(page: Page) -> None:
    """Give the page a bounded time to finish loading and its requests to end."""
    try:
        page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
    except Error:
        pass


def first(headers: dict[str, list[str]], name: str) -> str:
    """One header's first value, bounded."""
    return headers.get(name, [""])[0][:TEXT]


def probe(url: str) -> dict[str, object]:
    """Produce the summary of one probe of the application answering at the URL."""
    # One random word, a valid tag name, is the probe's markup and text, so no application can expect it.
    run = Probe(url, secrets.choice(string.ascii_lowercase) + secrets.token_hex(6))
    summary: dict[str, object] = {"routine": ROUTINE, "site": url, "answered": False, "findings": []}
    status, path, headers = run.entry()
    summary.update(status=status, entry=path[:TEXT])
    if not 200 <= status < 500:
        return summary
    kept = ("content-security-policy", "x-content-type-options", "x-frame-options", "server", "x-powered-by")
    shown = {name: first(headers, name) for name in kept if name in headers}
    policy = first(headers, "content-security-policy").lower()
    frame = first(headers, "x-frame-options").strip().upper()
    run.fetch(f"/{run.nonce}")
    exposed = run.exposed()
    browsed = run.browse()
    observed = {
        "no_content_type_options": first(headers, "x-content-type-options").strip().lower() != "nosniff",
        "no_frame_protection": frame not in ("DENY", "SAMEORIGIN") and "frame-ancestors" not in policy,
        "no_content_security_policy": not policy.strip(),
        "version_disclosed": any(VERSION.search(first(headers, name)) for name in ("server", "x-powered-by")),
        "exposed_files": bool(exposed),
        "error_disclosure": bool(run.errors),
        "reflected_markup": bool(browsed["reflected"]),
        "database_error": bool(run.database_errors),
        "session_cookie_flags": any(
            not cookie["http_only"] for cookie in cast(list[dict[str, object]], browsed["session_cookies"])
        ),
    }
    summary.update(
        answered=True,
        headers=shown,
        exposed=exposed,
        errors=run.errors,
        database_errors=run.database_errors,
        server_errors=run.server_errors,
        complete=run.left() > 0,
        **browsed,
        findings=sorted(name for name in PROBE_FINDINGS if observed[name]),
    )
    return summary


def fit(summary: dict[str, object]) -> str:
    """The summary as JSON, its longest lists shortened until it fits its bound; the findings stay whole."""
    while len(encoded := json.dumps(summary, sort_keys=True).encode()) > SUMMARY_BYTES:
        lists = [key for key, value in summary.items() if isinstance(value, list) and value and key != "findings"]
        if not lists:
            break
        longest = max(lists, key=lambda key: len(json.dumps(summary[key])))
        summary[longest] = cast(list[object], summary[longest])[:-1]
        summary["shortened"] = True
    return encoded.decode()


if __name__ == "__main__":
    print(fit(probe(sys.argv[1])))
    sys.exit(0)
