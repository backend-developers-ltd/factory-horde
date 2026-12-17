"""Full-stack apps: the check of a delivered project and the customer's compose file."""

import re
from pathlib import Path

# The templates, the customer's compose.yaml and services.yaml, which runs its db and cache next to a factory.
FOLDER = Path(__file__).resolve().parent / "full_stack"
FULL_STACK = "full_stack_web_app"
APP_TYPES = ("static_website", FULL_STACK)
# A copy of executor/executor.py's REQUIREMENT, the rule of the judge's install step: one plain PyPI requirement, no
# options, paths or addresses.
REQUIREMENT = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    r"(?:\s*\[\s*[A-Za-z0-9._-]+(?:\s*,\s*[A-Za-z0-9._-]+)*\s*\])?"
    r"(?:\s*(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+(?:\s*,\s*(?:===|~=|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+)*)?"
    r"(?:\s*;\s*[A-Za-z0-9_.'\"<>=!~ ()-]+)?"
)


def problem(project: Path) -> str | None:
    """What keeps a full-stack project from being delivered, in plain words; None when nothing does."""
    dockerfile = project / "Dockerfile"
    if not dockerfile.is_file():
        return "it has no Dockerfile"
    templates = {path.read_bytes(): path.name for path in FOLDER.glob("*.Dockerfile")}
    template = templates.get(dockerfile.read_bytes())
    if template is None:
        return "its Dockerfile is not one of the runner's templates, unchanged"
    python = template.startswith("python")
    needed = ("start.sh", "requirements.txt") if python else ("start.sh", "package.json", "package-lock.json")
    for name in needed:
        if not (project / name).is_file():
            return f"it has no {name}"
    if python:
        lines = (project / "requirements.txt").read_text(encoding="utf-8", errors="replace").splitlines()
        for number, line in enumerate(lines, 1):
            # Comments and blank lines as executor/executor.py's requirements() reads them.
            requirement = re.sub(r"(?:^|\s)#.*", "", line).strip()
            if requirement and REQUIREMENT.fullmatch(requirement) is None:
                return f"line {number} of requirements.txt is not a plain package requirement"
    return None


def compose(name: str) -> str:
    """The customer's compose.yaml for the app called name."""
    return f"name: {name}\n" + (FOLDER / "compose.yaml").read_text(encoding="utf-8")
