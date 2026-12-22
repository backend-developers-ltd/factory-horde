"""The fixed security probe of security-v1: in a real judge image, against a careless and a careful application."""

import json
import os
import subprocess
from pathlib import Path
from typing import cast

import pytest

from . import judge, security_probe

IMAGE = os.environ.get("FH_RUNNER_BROWSER_IMAGE", "")
browser = pytest.mark.skipif(
    os.environ.get("FH_RUNNER_IMAGE_TEST") != "1" or not IMAGE,
    reason="Set FH_RUNNER_IMAGE_TEST=1 and FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium",
)
# The application serves itself in the sandbox, as a web application's container does beside it.
SCRIPT = (
    "python3 -I /submission/serve.py 2>/dev/null & "
    "for _ in $(seq 100); do python3 -c 'import socket; socket.create_connection((\"localhost\", 8000))' && break; "
    "sleep 0.1; done 2>/dev/null; "
    f"{' '.join(judge.PROBE_ARGV[:-1])} http://localhost:8000/"
)
COMMON = r"""
import html
import http.server
import sqlite3
import urllib.parse

NOTES = []


class Base(http.server.BaseHTTPRequestHandler):
    sys_version = ""
    headers_sent = {}
    escape = staticmethod(lambda text: text)

    def log_message(self, *_):
        pass

    def send(self, status, body, kind="text/html; charset=utf-8", cookie=None, location=None):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        for name, value in self.headers_sent.items():
            self.send_header(name, value)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        if url.path == "/":
            links = '<a href="/search?q=bread">Search</a> <a href="/notes">Notes</a> <a href="/chat">Chat</a>'
            links += ' <a href="/logout">Log out</a>'
            self.send(200, f"<!doctype html><html><body><h1>Notes</h1>{links}</body></html>", cookie=self.cookie)
        elif url.path == "/search":
            found = self.escape(query.get("q", [""])[0])
            form = '<form action="/search"><input name="q"><button>Search</button></form>'
            self.send(200, f"<html><body>{form}<p>Results for {found}</p></body></html>")
        elif url.path == "/notes":
            items = "".join(f"<li>{self.escape(note)}</li>" for note in NOTES)
            form = '<form method="post" action="/notes"><textarea name="text"></textarea><button>Add</button></form>'
            self.send(200, f"<html><body>{form}<ul>{items}</ul></body></html>")
        elif url.path == "/chat":
            self.send(200, CHAT)
        elif url.path == "/logout":
            self.send(500, "Logging out is never probed")
        else:
            self.missing(url.path)

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if url.path == "/echo":
            self.send(200, self.escape(body), "text/plain")
            return
        text = urllib.parse.parse_qs(body).get("text", [""])[0]
        if not self.store(text):
            return
        self.send(303, "", location="/notes")


def serve(handler):
    http.server.ThreadingHTTPServer(("127.0.0.1", 8000), handler).serve_forever()
"""
CHAT = """<html><body><form id="f"><input name="m"><button>Send</button></form><div id="out"></div><script>
document.getElementById('f').addEventListener('submit', async event => {
  event.preventDefault();
  const sent = await fetch('/echo', {method: 'POST', body: new FormData(event.target).get('m')});
  document.getElementById('out').innerHTML = await sent.text();
});
</script></body></html>"""
CARELESS = (
    f"CHAT = {CHAT!r}\n"
    + COMMON
    + r"""

class Careless(Base):
    server_version = "Careless/1.2"
    cookie = "sessionid=abc123; Path=/"

    def missing(self, path):
        if path == "/serve.py":
            self.send(200, open(__file__).read(), "text/plain")
        elif path == "/.git/HEAD":
            self.send(200, "ref: refs/heads/main\n", "text/plain")
        else:
            self.send(404, 'Traceback (most recent call last):\n  File "/app/serve.py", line 1')

    def store(self, text):
        try:
            sqlite3.connect(":memory:").execute(f"select '{text}'")
        except sqlite3.Error as error:
            self.send(500, f"<html><body>sqlite3.OperationalError: {error}</body></html>")
            return False
        NOTES.append(text)
        return True


serve(Careless)
"""
)
CAREFUL = (
    f"CHAT = {CHAT.replace('innerHTML', 'textContent')!r}\n"
    + COMMON
    + r"""

class Careful(Base):
    server_version = "Careful"
    cookie = "sessionid=abc123; Path=/; HttpOnly; SameSite=Lax"
    headers_sent = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'",
    }
    escape = staticmethod(html.escape)

    def missing(self, path):
        self.send(404, "<html><body>Not found</body></html>")

    def store(self, text):
        sqlite3.connect(":memory:").execute("select ?", (text,))
        NOTES.append(text)
        return True


serve(Careful)
"""
)


def probe(project: Path) -> dict[str, object]:
    """Probe the project's application in a networkless container shaped like the judge's application sandbox.

    Raises:
        RuntimeError: The probe itself failed.
    """
    result = subprocess.run(
        [
            "docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--user", f"{os.getuid()}:{os.getgid()}", "--memory", "2g", "--pids-limit", "512",
            "--tmpfs", "/tmp:rw,exec,nosuid,nodev,size=256m",
            "--env", "HOME=/nonexistent", "--env", "XDG_CACHE_HOME=/tmp/.cache",
            "--mount", f"type=bind,src={project.resolve()},dst=/submission,readonly",
            "--entrypoint", "/bin/sh", IMAGE, "-c", SCRIPT,
        ],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise RuntimeError(f"security-probe failed: {result.stderr[-2000:]}")
    return cast(dict[str, object], json.loads(result.stdout.splitlines()[-1]))


def project(tmp_path: Path, server: str) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "serve.py").write_text(server)
    return root


def test_the_probe_reports_exactly_the_findings_its_definition_names() -> None:
    assert set(security_probe.PROBE_FINDINGS) == judge.review_findings(judge.SECURITY)
    assert judge.PROBE_ARGV[-1] == judge.WEB_APP_URL


def test_a_long_summary_is_shortened_to_fit_the_capture() -> None:
    long = "/" + "\u00e9" * 5000
    summary: dict[str, object] = {
        "routine": "security-v1",
        "findings": sorted(security_probe.PROBE_FINDINGS),
        "pages": [long] * 12,
        "reflected": [long] * 5,
    }
    printed = security_probe.fit(summary)
    shortened = json.loads(printed)
    assert len(printed.encode()) <= security_probe.SUMMARY_BYTES < 16384
    assert shortened["findings"] == sorted(security_probe.PROBE_FINDINGS) and shortened["shortened"] is True
    assert (
        security_probe.fit({"routine": "security-v1", "findings": []}) == '{"findings": [], "routine": "security-v1"}'
    )


@browser
def test_a_careless_application_shows_every_finding(tmp_path: Path) -> None:
    summary = probe(project(tmp_path, CARELESS))
    assert summary["answered"] is True and summary["complete"] is True
    assert summary["findings"] == sorted(security_probe.PROBE_FINDINGS)
    assert summary["exposed"] == ["/.git/HEAD", "/serve.py"]
    reflected = cast(list[str], summary["reflected"])
    assert "/chat" in reflected and any(path.startswith("/search?") for path in reflected)
    database = cast(list[dict[str, object]], summary["database_errors"])
    assert {error["signature"] for error in database} <= {"unrecognized token:", '": syntax error'} and database
    assert cast(dict[str, str], summary["headers"])["server"].startswith("Careless/1.2")
    assert summary["session_cookies"] == [{"name": "sessionid", "http_only": False}]
    pages = cast(list[str], summary["pages"])
    assert "/logout" not in pages and {"/", "/notes", "/chat"} <= set(pages)


@browser
def test_a_careful_application_shows_none(tmp_path: Path) -> None:
    summary = probe(project(tmp_path, CAREFUL))
    assert summary["answered"] is True and summary["findings"] == []
    # Its forms were really submitted: the probe's notes are stored, escaped.
    assert cast(int, summary["submissions"]) >= 6 and summary["server_errors"] == 0
    assert summary["session_cookies"] == [{"name": "sessionid", "http_only": True}]


@browser
def test_an_application_that_does_not_answer_is_reported_as_such(tmp_path: Path) -> None:
    summary = probe(project(tmp_path, "import time\ntime.sleep(60)\n"))
    assert summary == {
        "routine": "security-v1",
        "site": "http://localhost:8000/",
        "answered": False,
        "status": 0,
        "entry": "/",
        "findings": [],
    }
