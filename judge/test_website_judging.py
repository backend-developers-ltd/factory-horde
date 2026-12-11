"""A scripted website review through the real executor sandbox, file channel and browser image, without a model.

The model is fake, but every command runs in the executor's networkless application container with Chromium, and
the controller exchanges requests, captures and screenshots with the executor only through the runner channel.
"""

import hashlib
import json
import threading
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from executor.executor import ApplicationRunner
from executor.test_application_runner import BROWSER_IMAGE, application_runner
from executor.test_application_runner import pytestmark as real_docker

from .judge import ModelCall, RunnerChannel, Screenshot, as_object, evaluate, rubric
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
        "[visual-v1:render] The site renders cleanly at desktop and mobile widths.",
        "[visual-v1:layout] The page has a clear visual hierarchy and an orderly layout.",
        "[visual-v1:finish] Colour, typography and component styling look finished.",
        "[visual-v1:imagery] The page shows imagery of the bakery's products.",
    ],
}


def open_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, page: str, task: dict[str, Any]
) -> Generator[Session]:
    """Serve a judge job for a one-page site and a task through a live executor runner."""
    if not BROWSER_IMAGE:
        pytest.skip("Set FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium")
    root = tmp_path.resolve()
    runners = application_runner(root, BROWSER_IMAGE)
    runner = next(runners)
    submission = root / runner.request.output_dir
    (submission / "index.html").write_text(page)
    channel = root / runner.channel
    channel.mkdir(parents=True)
    specification = task["specification"].encode()
    inputs, report = root / "input", root / "report"
    inputs.mkdir()
    report.mkdir()
    manifest = json.loads((REPO / "spec/fixtures/protocol-v1/input-manifest.json").read_text())
    manifest["specification_sha256"] = hashlib.sha256(specification).hexdigest()
    (inputs / "task.json").write_text(json.dumps(manifest))
    (inputs / "specification.md").write_bytes(specification)
    evaluation = {"protocol_version": 1, "mode": "review", "requirements": task["requirements"]}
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
    yield from open_session(tmp_path, monkeypatch, (BEHAVIORAL / "site.html").read_text(), task)


@pytest.fixture
def visual_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Session]:
    yield from open_session(tmp_path, monkeypatch, CLEAN, VISUAL_TASK)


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
        {"id": i, "verdict": "met", "reason": "read", "evidence": "source", "check_ids": ["step-5"]} for i in (1, 2)
    ]
    read = command(shell("head -c 2000 /app/index.html"))
    scripted = FakeModel(*[yes] * 5, read, decision("finish", requirements=content))
    assert visual_session.evaluate(scripted) == 0
    review = json.loads((visual_session.report / "review.json").read_text())
    assert [item["verdict"] for item in review["requirements"]] == ["met"] * 6
    assert review["requirements"][2]["reason"] == "visual-v1 audit: no defects"
    visual = json.loads((visual_session.report / "visual.json").read_text())
    assert visual["audit"]["defects"] == [] and visual["audit"]["imagery"]["present"] is True
    images = [(visual_session.report / f"step-{number}.image.png").read_bytes() for number in (2, 3, 4)]
    assert all(image.startswith(PNG_SIGNATURE) for image in images)
    shown = [Screenshot(f"step-{number}", image) for number, image in zip((2, 3, 4), images, strict=True)]
    assert scripted.screenshots == [shown] * 7
    widths = [as_object(observation(visual_session, number)["image"])["width"] for number in (2, 3, 4)]
    assert widths == [1280, 390, 1280]
    assert len(checks(visual_session)) == 5
