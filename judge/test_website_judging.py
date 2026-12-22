"""Scripted website and web application reviews through the real executor, file channel and browser image.

The model is fake, but every command runs in the executor's application container with Chromium, and the controller
exchanges requests, captures and screenshots with the executor only through the runner channel. The web application
tests also build and run the project, and need FH_TEST_REGISTRY_NETWORK like executor/test_web_application.py.
"""

import hashlib
import json
import os
import threading
from collections.abc import Generator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from executor.executor import WEB_APP, ApplicationRunner
from executor.test_application_runner import BROWSER_IMAGE, application_runner
from executor.test_application_runner import pytestmark as real_docker

from .judge import (
    QUALITY,
    SECURITY,
    ModelCall,
    RunnerChannel,
    Screenshot,
    as_object,
    evaluate,
    review_questions,
    rubric,
)
from .test_judge import FakeModel, decision
from .test_site_audit import CLEAN

pytestmark = real_docker
REPO = Path(__file__).resolve().parents[1]
BEHAVIORAL = REPO / "localnet/fixtures/behavioral"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

SERVE = "python -m http.server 8000 -b 127.0.0.1 -d /app >/tmp/http.log 2>&1 </dev/null & echo started"
READY = """import time, urllib.request
for _ in range(50):
    try:
        page = urllib.request.urlopen("http://127.0.0.1:8000/").read().decode()
        print("ready" if "<h1>Shopping list</h1>" in page else "wrong page")
        break
    except OSError:
        time.sleep(0.2)
"""
ADD = """from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    context = p.chromium.launch_persistent_context("/tmp/profile", viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.goto("http://127.0.0.1:8000/")
    page.get_by_label("Item").fill("oat milk")
    page.get_by_role("button", name="Add", exact=True).click()
    page.screenshot(path="/tmp/shots/home.png")
    print("added", page.locator("li span").all_inner_texts())
    context.close()
"""
RELOAD = """from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    context = p.chromium.launch_persistent_context("/tmp/profile")
    page = context.new_page()
    page.goto("http://127.0.0.1:8000/")
    print("persisted", page.locator("li span").all_inner_texts())
    context.close()
"""


@dataclass
class Session:
    """Judge directories wired to a live executor runner that serves the channel like the executor loop."""

    inputs: Path
    submission: Path
    report: Path
    runner: ApplicationRunner
    channel: Path
    retained: Path

    def evaluate(self, call: ModelCall) -> int:
        """Judge the submission through the live runner channel."""
        return evaluate(self.inputs, self.submission, self.report, call, sandbox=RunnerChannel(self.channel))


def refuse_pending(channel: Path, error: BaseException) -> None:
    """Answer unanswered requests with a runner failure, as the executor does, so the controller stops waiting."""
    for request in channel.glob("*.request.json"):
        response = request.with_name(request.name.replace(".request.", ".response."))
        if not response.exists():
            partial = response.with_name(f".{response.name}.tmp")
            result = {"command": json.loads(request.read_text()), "result": {"failure": f"Runner failed: {error!r}"}}
            partial.write_text(json.dumps(result))
            partial.replace(response)


def command(argv: list[str], stdin: str = "") -> dict[str, object]:
    return decision(argv=argv, stdin=stdin, purpose="Exercise the site")


def shell(script: str) -> list[str]:
    return ["/bin/sh", "-c", script]


def view(path: str) -> dict[str, object]:
    return decision("view", argv=[path], purpose="See the page after adding an item")


def finish(*checks: list[str]) -> dict[str, object]:
    verdicts = [
        {"id": index, "verdict": "met", "reason": "observed", "evidence": "observed", "check_ids": check_ids}
        for index, check_ids in enumerate(checks, 1)
    ]
    return decision("finish", requirements=verdicts)


SCRIPTED = (
    command(shell(SERVE)),
    command(["python", "-"], READY),
    command(shell("mkdir -p /tmp/shots && python -"), ADD),
    command(["python", "-"], RELOAD),
    view("/tmp/shots/home.png"),
)
CHECKS = (["step-2", "step-5"], ["step-3", "step-4"], ["step-3", "step-4"], ["step-3", "step-4"], ["step-5"])


VISUAL_TASK = {
    "specification": "Build a static website for a bakery with index.html in the project root.",
    "requirements": [
        "The home page names the bakery.",
        "The home page lists the opening hours.",
    ],
    "check_weight": {"task-requirements": 1, "visual-v1": 1},
}


def open_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], task: dict[str, Any]
) -> Generator[Session]:
    """Serve a judge job for a project and a task through a live executor runner."""
    if not BROWSER_IMAGE:
        pytest.skip("Set FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium")
    web_app = task.get("app_type") == WEB_APP
    network = os.environ.get("FH_TEST_REGISTRY_NETWORK", "")
    if web_app and not network:
        pytest.skip("Requires a registry proxy on its configured template network")
    root = tmp_path.resolve()
    runners = application_runner(
        root,
        BROWSER_IMAGE,
        registry_network=network if web_app else "",
        ledger={"app_type": WEB_APP} if web_app else {},
        duration=timedelta(minutes=10 if web_app else 3),
    )
    runner = next(runners)
    submission = root / runner.request.output_dir
    for name, content in files.items():
        (submission / name).write_text(content)
    channel = root / runner.channel
    channel.mkdir(parents=True)
    specification = task["specification"].encode()
    inputs, report = root / "input", root / "report"
    inputs.mkdir()
    report.mkdir()
    fixture = "input-manifest-web-app" if web_app else "input-manifest"
    manifest = json.loads((REPO / f"spec/fixtures/protocol-v1/{fixture}.json").read_text())
    manifest["specification_sha256"] = hashlib.sha256(specification).hexdigest()
    (inputs / "task.json").write_text(json.dumps(manifest))
    (inputs / "specification.md").write_bytes(specification)
    evaluation = {"protocol_version": 1, "mode": "review", "requirements": task["requirements"]}
    if "check_weight" in task:
        evaluation["check_weight"] = task["check_weight"]
    (inputs / "evaluation.json").write_text(json.dumps(evaluation))
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://inference-proxy.invalid:8080")
    stop, failures = threading.Event(), list[BaseException]()

    def serve() -> None:
        while not stop.is_set():
            if failures:
                refuse_pending(channel, failures[0])
            else:
                try:
                    runner.tick()
                except Exception as error:  # noqa: BLE001 - surfaced to the waiting controller and asserted below
                    failures.append(error)
                    continue
            stop.wait(0.2)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield Session(inputs, submission, report, runner, channel, root / "control/executor")
    finally:
        stop.set()
        thread.join(timeout=30)
        runner.stop()
        for _ in runners:
            pass
    assert not failures


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Session]:
    task = json.loads((BEHAVIORAL / "site-task.json").read_text())
    yield from open_session(tmp_path, monkeypatch, {"index.html": (BEHAVIORAL / "site.html").read_text()}, task)


@pytest.fixture
def visual_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Session]:
    yield from open_session(tmp_path, monkeypatch, {"index.html": CLEAN}, VISUAL_TASK)


def checks(session: Session) -> list[str]:
    return sorted(path.name for path in session.retained.glob(f"{session.runner.request.job_id}.check-*.json"))


def observation(session: Session, step: int) -> dict[str, object]:
    return json.loads((session.report / f"step-{step}.observation.json").read_text())["outcome"]


def test_scripted_review_drives_chromium_and_shows_the_viewed_screenshot(session: Session) -> None:
    model = FakeModel(*SCRIPTED, finish(*CHECKS))
    assert session.evaluate(model) == 0
    report = json.loads((session.report / "report.json").read_text())
    assert report["score"] == 1.0 and report["failure"] is None
    assert observation(session, 2)["stdout"] == "ready\n"
    assert "added ['oat milk']" in str(observation(session, 3)["stdout"])
    assert "persisted ['oat milk']" in str(observation(session, 4)["stdout"])
    image = (session.report / "step-5.image.png").read_bytes()
    assert image.startswith(PNG_SIGNATURE)
    digest = hashlib.sha256(image).hexdigest()
    viewed = observation(session, 5)
    assert viewed["exit_code"] == 0 and viewed["image"] == {
        "sha256": digest,
        "bytes": len(image),
        "width": 390,
        "height": 844,
        "media_type": "image/png",
    }
    assert (session.channel / "images" / f"{digest}.png").read_bytes() == image
    assert all(shown == [] for shown in model.screenshots[:5])
    assert model.screenshots[5] == [Screenshot("step-5", image)]
    assert len(checks(session)) == len(SCRIPTED)


def test_interrupted_review_recovers_the_screenshot_without_executing_again(session: Session) -> None:
    with pytest.raises(OSError):
        session.evaluate(FakeModel(*SCRIPTED, OSError("lost")))
    executed = checks(session)
    image = (session.report / "step-5.image.png").read_bytes()
    model = FakeModel(finish(*CHECKS))
    assert session.evaluate(model) == 0
    assert model.screenshots[0] == [Screenshot("step-5", image)]
    assert checks(session) == executed and len(executed) == len(SCRIPTED)
    assert json.loads((session.report / "report.json").read_text())["score"] == 1.0


def test_viewing_a_non_image_shows_the_refusal_and_no_screenshot(session: Session) -> None:
    unmet = [
        {"id": index, "verdict": "unmet", "reason": "not shown", "evidence": "observed", "check_ids": ["step-1"]}
        for index in range(1, 6)
    ]
    model = FakeModel(view("/app/index.html"), decision("finish", requirements=unmet))
    assert session.evaluate(model) == 0
    viewed = observation(session, 1)
    assert viewed["exit_code"] != 0 and "not a PNG image" in str(viewed["stderr"])
    assert "image" not in viewed and not (session.report / "step-1.image.png").exists()
    assert model.screenshots[1] == []


def test_fixed_routine_audits_and_views_in_the_real_sandbox(visual_session: Session) -> None:
    questions = [item["id"] for items in rubric().values() for item in items]
    yes = {"structured_output": {"answers": [{"id": q, "answer": "yes", "observation": "seen"} for q in questions]}}
    content = [
        {"id": i, "verdict": "met", "reason": "read", "evidence": "observed", "check_ids": ["step-5"]} for i in (1, 2)
    ]
    read = command(shell("head -c 2000 /app/index.html"))
    scripted = FakeModel(*[yes] * 5, read, decision("finish", requirements=content))
    assert visual_session.evaluate(scripted) == 0
    review = json.loads((visual_session.report / "review.json").read_text())
    assert [item["verdict"] for item in review["requirements"]] == ["met"] * 6
    assert review["requirements"][2]["reason"] == "visual-v1 audit: every rule holds"
    assert [category["score"] for category in review["categories"]] == [1.0, 1.0]
    visual = json.loads((visual_session.report / "visual.json").read_text())
    assert visual["audit"]["defects"] == [] and visual["audit"]["imagery"]["present"] is True
    assert set(visual["outcomes"].values()) == {True}
    images = [(visual_session.report / f"step-{number}.image.png").read_bytes() for number in (2, 3, 4)]
    assert all(image.startswith(PNG_SIGNATURE) for image in images)
    shown = [Screenshot(f"step-{number}", image) for number, image in zip((2, 3, 4), images, strict=True)]
    assert scripted.screenshots == [shown] * 7
    widths = [as_object(observation(visual_session, number)["image"])["width"] for number in (2, 3, 4)]
    assert widths == [1280, 390, 1280]
    assert len(checks(visual_session)) == 5


def guest_book(variant: str) -> dict[str, str]:
    """A variant of the guest book, made from the fixture as its behavioral factory does."""
    files = {path.name: path.read_text() for path in (BEHAVIORAL / "webapp").iterdir() if path.is_file()}
    change = {
        "working": ("", ""),
        "partial": ("const store = postgres;", "const store = memory;"),
        "broken": ("const port = 80;", "const port = 8080;"),
    }[variant]
    assert change[0] in files["server.js"]
    return {**files, "server.js": files["server.js"].replace(*change)}


@pytest.fixture
def guest_book_session(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Session]:
    task = json.loads((BEHAVIORAL / "webapp-task.json").read_text())
    task["check_weight"] = {"task-requirements": 1, "visual-v1": 1}
    yield from open_session(tmp_path, monkeypatch, guest_book(request.param), task)


SIGNED = """from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch()
    ada, ben = browser.new_context().new_page(), browser.new_context().new_page()
    ada.goto("http://localhost/")
    print("secure", ada.evaluate("window.isSecureContext"))
    ada.get_by_label("Name").fill("Ada")
    ada.get_by_label("Message").fill("<b>hello</b>")
    ada.get_by_role("button", name="Sign").click()
    ben.goto("http://localhost/")
    print("ben sees", ben.get_by_role("listitem").all_inner_texts())
    ben.get_by_role("button", name="Sign").click()
    print("refused", ben.get_by_role("alert").inner_text())
    browser.close()
"""
LISTED = """from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    page = p.chromium.launch().new_page()
    page.goto("http://localhost/")
    print("after restart", page.get_by_role("listitem").all_inner_texts())
"""
YES = {
    "structured_output": {
        "answers": [{"id": q["id"], "answer": "yes", "observation": "seen"} for qs in rubric().values() for q in qs]
    }
}


@pytest.mark.parametrize(
    ("guest_book_session", "working"),
    [("working", True), ("partial", False)],
    indirect=["guest_book_session"],
)
def test_web_application_is_built_audited_and_tested_across_a_restart(
    guest_book_session: Session, working: bool
) -> None:
    session = guest_book_session
    verdicts = [
        {"id": i, "verdict": "met", "reason": "seen", "evidence": "observed", "check_ids": ["step-6"]}
        for i in range(1, 6)
    ]
    verdicts[4] |= {"verdict": "met" if working else "unmet", "check_ids": ["step-8"]}
    model = FakeModel(
        *[YES] * 5,
        command(["timeout", "60", "python", "-"], SIGNED),
        decision("app", argv=["restart"], purpose="Check that entries last"),
        command(["timeout", "60", "python", "-"], LISTED),
        decision("finish", requirements=verdicts),
    )
    assert session.evaluate(model) == 0
    assert "status 200" in str(observation(session, 1)["stdout"])
    audit = json.loads((session.report / "visual.json").read_text())["audit"]
    assert audit["site"] == "http://localhost/" and audit["rendered"] is True and audit["defects"] == []
    signed = str(observation(session, 6)["stdout"])
    assert "secure True\nben sees ['Ada: <b>hello</b>']\nrefused Enter your name and a message.\n" == signed
    entries = "['Ada: <b>hello</b>']" if working else "[]"
    assert observation(session, 8)["stdout"] == f"after restart {entries}\n"
    report = json.loads((session.report / "report.json").read_text())
    assert report["categories"]["task-requirements"] == (1.0 if working else 0.8)


@pytest.mark.parametrize("guest_book_session", ["broken"], indirect=True)
def test_web_application_on_the_wrong_port_scores_zero_without_a_model_call(guest_book_session: Session) -> None:
    model = FakeModel()
    assert guest_book_session.evaluate(model) == 0
    report = json.loads((guest_book_session.report / "report.json").read_text())
    assert report["score"] == 0.0 and model.calls == []
    reason = json.loads((guest_book_session.report / "review.json").read_text())["requirements"][0]["reason"]
    assert "No HTML answer on port 80 within 90 seconds" in reason and "Guest book is ready" in reason


def every_yes(check: str) -> dict[str, object]:
    """A checklist reply of a reviewed check that answers yes to every question."""
    answers = [{"id": q["id"], "answer": "yes", "observation": "seen"} for q in review_questions(check)]
    return {"structured_output": {"answers": answers}}


GREET = "def greet(name):\n    return f'Hello, {name}!'\n"
QUALITY_TASK = {
    "specification": "Write a Python greet function.",
    "requirements": ["greet('Ada') returns 'Hello, Ada!'."],
    "check_weight": {"code-quality-v1": 1},
}
TESTED = {
    "greet.py": GREET,
    "test_greet.py": "from greet import greet\n\n\ndef test_greet():\n    assert greet('Ada') == 'Hello, Ada!'\n",
    "package.json": json.dumps({"name": "greet", "private": True, "scripts": {"test": "node --test"}}),
    "greet.test.js": "const test = require('node:test');\nconst assert = require('node:assert');\n"
    "test('adds', () => assert.equal(1 + 1, 2));\n",
}


@pytest.fixture
def quality_session(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Session]:
    files = dict(TESTED)
    if request.param == "failing":
        files["test_greet.py"] = files["test_greet.py"].replace("'Hello, Ada!'", "'Hi, Ada!'")
    yield from open_session(tmp_path, monkeypatch, files, QUALITY_TASK)


@pytest.mark.parametrize(
    ("quality_session", "tests"), [("passing", "met"), ("failing", "partial")], indirect=["quality_session"]
)
def test_code_quality_runs_the_projects_own_tests_in_the_sandbox(quality_session: Session, tests: str) -> None:
    session = quality_session
    model = FakeModel(*[every_yes(QUALITY)] * 3, finish(["step-1"]))
    assert session.evaluate(model) == 0
    python, node = observation(session, 1), observation(session, 2)
    assert python["exit_code"] == (0 if tests == "met" else 1), python
    assert node["exit_code"] == 0, node
    review = json.loads((session.report / "review.json").read_text())
    assert [item["verdict"] for item in review["requirements"]] == ["met"] * 5 + [tests]
    graded = json.loads((session.report / "code-quality.json").read_text())
    assert graded["findings"] == ([] if tests == "met" else ["tests_failed"])
    assert f"FILE greet.py\n{GREET}" in model.calls[0][1]


@pytest.fixture
def secured_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Session]:
    task = json.loads((BEHAVIORAL / "webapp-task.json").read_text())
    task["check_weight"] = {"task-requirements": 1, "security-v1": 1, "code-quality-v1": 1}
    yield from open_session(tmp_path, monkeypatch, guest_book("working"), task)


def test_security_probes_the_running_web_application(secured_session: Session) -> None:
    session = secured_session
    criteria = json.loads((session.inputs / "evaluation.json").read_text())["requirements"]
    verdicts = [
        {"id": i, "verdict": "met", "reason": "seen", "evidence": "observed", "check_ids": ["step-2"]}
        for i in range(1, len(criteria) + 1)
    ]
    model = FakeModel(*[every_yes(QUALITY)] * 3, *[every_yes(SECURITY)] * 3, decision("finish", requirements=verdicts))
    assert session.evaluate(model) == 0
    probe = json.loads((session.report / "security.json").read_text())["probe"]
    # The guest book escapes what it shows and stores it with parameters, but sends no protective headers.
    assert probe["answered"] is True and probe["status"] == 200 and probe["forms"] == 1
    assert probe["findings"] == ["no_content_security_policy", "no_content_type_options", "no_frame_protection"]
    assert probe["submissions"] == 2 and probe["reflected"] == [] and probe["database_errors"] == []
    review = json.loads((session.report / "review.json").read_text())
    security = review["requirements"][len(criteria) + 5 :]
    assert [item["verdict"] for item in security] == ["unmet", "met", "met", "met", "met"]
