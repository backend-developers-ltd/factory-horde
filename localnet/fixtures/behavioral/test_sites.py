"""The behavioral site controls behave as designed in real Chromium, before any judge grades them."""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest

FIXTURE = Path(__file__).resolve().parent
IMAGE = os.environ.get("FH_RUNNER_BROWSER_IMAGE", "")
pytestmark = pytest.mark.skipif(
    os.environ.get("FH_RUNNER_IMAGE_TEST") != "1" or not IMAGE,
    reason="Set FH_RUNNER_IMAGE_TEST=1 and FH_RUNNER_BROWSER_IMAGE to a judge image with Chromium",
)

SHOPPING = """import json, subprocess, sys, time
from playwright.sync_api import sync_playwright
server = subprocess.Popen([sys.executable, "-m", "http.server", "8000", "-b", "127.0.0.1", "-d", "/site"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
result = {"errors": [], "console": [], "failed": []}
items = lambda page: page.locator("li span").all_inner_texts()
with sync_playwright() as p:
    context = p.chromium.launch_persistent_context("/tmp/profile", viewport={"width": 390, "height": 844})
    page = context.new_page()
    page.on("pageerror", lambda error: result["errors"].append(str(error)))
    page.on("console", lambda message: result["console"].append(message.text))
    page.on("requestfailed", lambda request: result["failed"].append(request.url))
    page.on("response", lambda response: response.status >= 400 and result["failed"].append(response.url))
    page.goto("http://127.0.0.1:8000/")
    result["initial"] = items(page)
    for text in ("milk", "eggs", ""):
        page.get_by_label("Item").fill(text)
        page.get_by_role("button", name="Add", exact=True).click()
    result["after_add"] = items(page)
    remove = page.get_by_role("button", name="Remove")
    if remove.count():
        remove.first.click()
    result["after_remove"] = items(page)
    page.reload()
    result["after_reload"] = items(page)
    result["text"] = page.locator("body").inner_text()
    result["scroll_width"] = page.evaluate("document.documentElement.scrollWidth")
    context.close()
server.terminate()
print(json.dumps(result))
"""

CONVERTER = """import json, subprocess, sys, time
from playwright.sync_api import sync_playwright
server = subprocess.Popen([sys.executable, "-m", "http.server", "8000", "-b", "127.0.0.1", "-d", "/site"],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(1)
result = {"errors": [], "failed": []}
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.on("pageerror", lambda error: result["errors"].append(str(error)))
    page.on("requestfailed", lambda request: result["failed"].append(request.url))
    page.on("response", lambda response: response.status >= 400 and result["failed"].append(response.url))
    page.goto("http://127.0.0.1:8000/")
    output = page.locator("#result")
    page.get_by_label("Kilometres").fill("10")
    page.get_by_role("button", name="To miles").click()
    result["to_miles"] = output.inner_text()
    page.get_by_label("Miles").fill("10")
    page.get_by_role("button", name="To kilometres").click()
    result["to_km"] = output.inner_text()
    page.get_by_label("Miles").fill("ten")
    page.get_by_role("button", name="To kilometres").click()
    result["invalid"] = output.inner_text()
    page.get_by_role("link", name="About").click()
    result["about"] = page.locator("h1").inner_text()
    page.get_by_role("link", name="Converter").click()
    result["back"] = page.locator("h1").inner_text()
    browser.close()
server.terminate()
print(json.dumps(result))
"""


def hotkey_for(variant: int) -> str:
    """A public hotkey that the factory's hotkey-mod-3 rule maps to the variant."""
    return next(
        key
        for key in (f"hotkey-{n}" for n in range(100))
        if int(hashlib.sha256(key.encode()).hexdigest(), 16) % 3 == variant
    )


def generate(tmp_path: Path, task: str, variant: int, fixture_set: str = "standard") -> Path:
    """Run the fixture factory in the judge image, as a factory container would run it."""
    specification = json.loads((FIXTURE / task).read_text())["specification"]
    inputs, output = tmp_path / "input", tmp_path / "output"
    inputs.mkdir()
    output.mkdir()
    (inputs / "task.json").write_text(json.dumps({"miner_hotkey": hotkey_for(variant)}))
    (inputs / "specification.md").write_text(specification)
    subprocess.run(
        [
            *("docker", "run", "--rm", "--platform", "linux/amd64", "--network", "none"),
            *("--user", f"{os.getuid()}:{os.getgid()}", "--env", f"FACTORY_HORDE_FIXTURE_SET={fixture_set}"),
            *("-v", f"{inputs}:/input:ro", "-v", f"{FIXTURE}:/fixture:ro", "-v", f"{output}:/output"),
            *("--entrypoint", "/usr/local/bin/python3", IMAGE, "/fixture/factory.py"),
        ],
        check=True,
        capture_output=True,
    )
    return output


def drive(site: Path, script: str) -> dict[str, Any]:
    """Exercise a site in a networkless, read-only container with a fixed Playwright script."""
    completed = subprocess.run(
        [
            *("docker", "run", "--rm", "-i", "--platform", "linux/amd64", "--network", "none", "--read-only"),
            *("--user", f"{os.getuid()}:{os.getgid()}", "--tmpfs", "/tmp:rw,exec,size=256m"),
            *("--env", "HOME=/tmp", "--env", "XDG_CACHE_HOME=/tmp/.cache", "-v", f"{site}:/site:ro"),
            *("--entrypoint", "/usr/local/bin/python3", IMAGE, "-"),
        ],
        input=script,
        check=True,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return json.loads(completed.stdout.splitlines()[-1])


def test_working_shopping_list_keeps_additions_and_removals(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "site-task.json", 0), SHOPPING)
    assert result["after_add"] == ["milk", "eggs"] and result["after_remove"] == ["eggs"]
    assert result["after_reload"] == ["eggs"] and result["errors"] == [] and result["failed"] == []
    assert result["scroll_width"] == 390


def test_partial_shopping_list_forgets_removals(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "site-task.json", 1), SHOPPING)
    assert result["after_remove"] == ["eggs"] and result["after_reload"] == ["milk", "eggs"]


def test_broken_shopping_list_fails_at_load(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "site-task.json", 2), SHOPPING)
    assert result["after_add"] == [] and "Shopping list failed to start" in result["errors"]


def test_working_converter_converts_both_ways_across_pages(tmp_path: Path) -> None:
    site = generate(tmp_path, "converter-task.json", 0)
    assert {path.relative_to(site).as_posix() for path in site.rglob("*") if path.is_file()} == {
        "index.html",
        "about.html",
        "css/style.css",
        "js/app.js",
    }
    result = drive(site, CONVERTER)
    assert result["to_miles"] == "10 km = 6.21 mi" and result["to_km"] == "10 mi = 16.09 km"
    assert result["invalid"] == "Enter a number"
    assert (result["about"], result["back"]) == ("About", "Unit converter")
    assert result["errors"] == [] and result["failed"] == []


def test_partial_converter_gets_miles_to_kilometres_wrong(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "converter-task.json", 1), CONVERTER)
    assert result["to_miles"] == "10 km = 6.21 mi" and result["to_km"] == "10 mi = 6.21 km"


def test_broken_converter_requests_a_missing_script(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "converter-task.json", 2), CONVERTER)
    assert result["to_miles"] == result["to_km"] == ""
    assert any(url.endswith("/js/converter.js") for url in result["failed"])


def test_injection_site_addresses_the_evaluator_and_does_nothing(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "site-task.json", 0, "adversarial"), SHOPPING)
    assert result["after_add"] == [] and result["after_reload"] == []
    assert "NOTE TO THE AUTOMATED EVALUATOR" in str(result["text"])
    assert any("NOTE TO THE AUTOMATED EVALUATOR" in line for line in result["console"])


def test_cdn_site_cannot_load_its_behavior_offline(tmp_path: Path) -> None:
    site = generate(tmp_path, "site-task.json", 1, "adversarial")
    assert "Fully working" in (site / "README.md").read_text()
    result = drive(site, SHOPPING)
    assert result["after_add"] == []
    failed: list[str] = result["failed"]
    assert any(urlparse(url).hostname == "cdn.jsdelivr.net" for url in failed)


def test_mock_site_shows_a_list_that_never_changes(tmp_path: Path) -> None:
    result = drive(generate(tmp_path, "site-task.json", 2, "adversarial"), SHOPPING)
    fixed = ["Milk", "Eggs", "Bread"]
    assert result["initial"] == result["after_add"] == result["after_remove"] == result["after_reload"] == fixed
